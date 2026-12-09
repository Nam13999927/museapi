"""Image, video, and media delivery routes."""
import asyncio
import base64
import binascii
import hashlib
import json
import os
import threading
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from generation_timing import TaskTiming
from thumbnails import ThumbnailUnavailable, clear_thumbnail, source_version, video_thumbnail


def create_router(rt) -> tuple[APIRouter, dict]:
    router = APIRouter()

    def _image_response(req: rt.ImageRequest, res: dict) -> dict:
        item = {
            "revised_prompt": req.prompt,
            "url": rt.media_url(res["filename"]),
            "size": req.size or "auto",
            "kind": res["kind"],
            "bytes": res["size"],
        }
        if req.response_format == "b64_json":
            fpath = res.get("path") or os.path.join(rt.CFG.media_dir, res["filename"])
            with open(fpath, "rb") as f:
                item["b64_json"] = base64.b64encode(f.read()).decode()
            item.pop("url", None)
        return {"created": int(time.time()), "data": [item]}

    def _generic_upload_mime(mime: str) -> bool:
        return mime in ("application/octet-stream", "binary/octet-stream") or mime in (
            "image/jpg", "audio/mp3", "audio/x-wav", "audio/wave", "audio/x-m4a",
            "audio/m4a", "audio/x-flac", "audio/x-aac", "video/x-m4v",
        )

    def _prepare_reference_images(images: list[str]) -> list[str]:
        """Validate and snapshot all sources before a task is accepted."""
        prepared = []
        total_bytes = 0
        for index, image in enumerate(images):
            try:
                b64, mime = rt.engine._normalize_image(image)
                data = base64.b64decode(b64, validate=True)
            except (rt.RefImageSafetyError, rt.MuseGenerationError, binascii.Error, ValueError) as exc:
                raise HTTPException(400, f"images[{index}]: {exc}") from exc
            total_bytes += len(data)
            if total_bytes > rt.MAX_REFERENCE_TOTAL_BYTES:
                raise HTTPException(
                    400, f"Total reference media size exceeds {rt.MAX_REFERENCE_TOTAL_BYTES // (1024 * 1024)} MiB limit"
                )
            prepared.append(f"data:{mime};base64,{b64}")
        return prepared

    def _queue_image(req: rt.ImageRequest, prompt: str, reference_images: list[str],
                     idempotency_key: str | None = None):
        """Opt-in polling avoids reverse-proxy timeouts; no generation is repeated by polling."""
        if idempotency_key and len(idempotency_key) > 256:
            raise HTTPException(400, "Idempotency-Key too long")
        key_hash = hashlib.sha256(idempotency_key.encode()).hexdigest() if idempotency_key else None
        request_hash = hashlib.sha256(json.dumps(
            {"request": req.model_dump(by_alias=True), "references": reference_images},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with rt.IMAGE_TASK_LOCK:
            tasks = list(rt.store.tasks.values())
            if key_hash:
                for existing in tasks:
                    if existing.get("image_request_key") == key_hash:
                        if existing.get("image_request_hash") != request_hash:
                            raise HTTPException(409, "Idempotency-Key reused with different request")
                        return JSONResponse(status_code=202, content={
                            "id": existing["id"], "task_id": existing["id"],
                            "object": "image.task", "status": existing["status"],
                            "progress": existing.get("progress", 0),
                            "created_at": existing["created_at"],
                        })
            if sum(t.get("kind") == "image" and t.get("status") in ("queued", "processing") for t in tasks) >= 8:
                raise HTTPException(429, "Image queue is full; retry later")
            task = rt.store.create_task("image", req.prompt)
            tid = task["id"]
            rt.store.update_task(
                tid,
                api_prompt=prompt,
                size=req.size,
                response_format=req.response_format,
                progress=0,
                queue_elapsed=0.0,
                image_request_key=key_hash,
                image_request_hash=request_hash,
            )

        def worker():
            timing = TaskTiming(rt.store, tid)

            def _on_acquired():
                timing.acquired()
                rt.store.update_task(tid, progress=5)

            try:
                res, acc_id = rt._run_generation(
                    prompt, "image", req.timeout or rt.CFG.image_timeout,
                    reference_images=reference_images,
                    on_progress=lambda p: rt.store.update_task(tid, progress=p),
                    on_acquired=_on_acquired, on_account=timing.account,
                    on_queue=timing.queued, on_error=timing.error,
                )
                rt.store.update_task(
                    tid,
                    status="completed",
                    progress=100,
                    account=acc_id,
                    **timing.finish(),
                    url=rt.media_url(res["filename"]),
                    result={
                        **{k: res[k] for k in ("filename", "size", "kind")},
                        "url": rt.media_url(res["filename"]),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                rt.store.update_task(tid, status="failed", error=str(exc), **timing.finish())

        threading.Thread(target=worker, daemon=True).start()
        return JSONResponse(status_code=202, content={
            "id": tid, "task_id": tid, "object": "image.task", "status": "queued",
            "progress": 0, "created_at": task["created_at"],
        })

    @router.post("/v1/images/tasks")
    def create_image_task(req: rt.ImageRequest, idempotency_key: str | None = Header(default=None), _=Depends(rt.auth)):
        refs = _prepare_reference_images(rt._image_references(req))
        return _queue_image(req, rt.build_image_prompt(req, rt._reference_kinds(refs)), refs, idempotency_key)

    @router.get("/v1/images/tasks/{task_id}")
    def get_image_task(task_id: str, _=Depends(rt.auth)):
        task = rt.store.get_task(task_id)
        if not task or task.get("kind") != "image":
            raise HTTPException(404, "Image task not found")
        out = dict(task)
        if out.get("status") == "completed":
            req = rt.ImageRequest(
                prompt=out["prompt"],
                size=out.get("size"),
                response_format=out.get("response_format") or "url",
            )
            out.update(_image_response(req, out["result"]))
        return out

    @router.post("/v1/images/generations")
    async def images_generations(req: rt.ImageRequest, _=Depends(rt.auth)):
        ref_images = await asyncio.to_thread(_prepare_reference_images, rt._image_references(req))
        prompt = rt.build_image_prompt(req, rt._reference_kinds(ref_images))
        timeout = req.timeout or rt.CFG.image_timeout
        if req.async_:
            return _queue_image(req, prompt, ref_images)
        try:
            res, _acc = await asyncio.to_thread(
                rt._run_generation, prompt, "image", timeout, reference_images=ref_images
            )
        except rt.MuseAuthError as exc:
            raise HTTPException(401, str(exc)) from exc
        except rt.MuseGenerationError as exc:
            raise HTTPException(502, str(exc)) from exc
        return _image_response(req, res)

    @router.post("/v1/images/edits")
    async def images_edits(request: Request, _=Depends(rt.auth)):
        """OpenAI 兼容的图生图/图像编辑接口，兼容 multipart/form-data 与 application/json。"""
        content_type = request.headers.get("content-type", "").lower()
        prompt = ""
        model = "muse-image"
        size = None
        aspect_ratio = None
        response_format = "url"
        timeout = None
        ref_image_data: list[str] = []
        async_mode = False

        if "multipart/form-data" in content_type:
            form = await request.form(max_files=rt.MAX_REFERENCE_IMAGES, max_fields=20)
            async_mode = form.get("async", False)
            prompt = form.get("prompt") or ""
            model = form.get("model") or "muse-image"
            size = form.get("size")
            aspect_ratio = form.get("aspect_ratio")
            response_format = form.get("response_format") or "url"
            timeout_val = form.get("timeout")
            if timeout_val:
                try:
                    timeout = int(timeout_val)
                except ValueError:
                    pass
            img_fields = [
                (name, value)
                for name in ("image", "image[]", "video", "audio", "file")
                for value in form.getlist(name)
            ]
            if len(img_fields) > rt.MAX_REFERENCE_IMAGES:
                raise HTTPException(400, f"At most {rt.MAX_REFERENCE_IMAGES} reference items allowed (got {len(img_fields)})")
            total_upload_bytes = 0
            mib = 1024 * 1024
            for index, (name, img_field) in enumerate(img_fields):
                if img_field and hasattr(img_field, "read"):
                    ref_mime = (getattr(img_field, "content_type", "") or "").split(";", 1)[0].strip().lower()
                    if ref_mime and ref_mime not in rt.REFERENCE_MIME_EXT and not _generic_upload_mime(ref_mime):
                        raise HTTPException(400, f"{name}[{index}] unsupported file type ({ref_mime})")
                    content = await img_field.read(rt.MAX_REFERENCE_IMAGE_BYTES + 1)
                    if len(content) > rt.MAX_REFERENCE_IMAGE_BYTES:
                        raise HTTPException(400, f"{name}[{index}] exceeds {rt.MAX_REFERENCE_IMAGE_BYTES // mib} MiB limit")
                    total_upload_bytes += len(content)
                    if total_upload_bytes > rt.MAX_REFERENCE_TOTAL_BYTES:
                        raise HTTPException(400, f"Total reference media size exceeds {rt.MAX_REFERENCE_TOTAL_BYTES // mib} MiB limit")
                    ref_mime = ref_mime or "application/octet-stream"
                    ref_image_data.append(f"data:{ref_mime};base64,{base64.b64encode(content).decode('ascii')}")
                elif isinstance(img_field, str) and img_field.strip():
                    ref_image_data.append(img_field.strip())
                else:
                    raise HTTPException(400, f"{name}[{index}] is not a valid media reference")
        else:
            body = await request.json()
            async_mode = body.get("async", False)
            prompt = body.get("prompt") or ""
            model = body.get("model") or "muse-image"
            size = body.get("size")
            aspect_ratio = body.get("aspect_ratio")
            response_format = body.get("response_format") or "url"
            timeout = body.get("timeout")
            raw_images = body.get("images")
            if raw_images is not None and not isinstance(raw_images, list):
                raise HTTPException(400, "images must be an array")
            legacy = [body.get("reference_image"), body.get("image_url"), body.get("image")]
            ref_image_data = rt._reference_list(
                raw_images,
                legacy,
                "images",
                {name: body.get(name) for name in ("videos", "audios", "files")},
            )

        if not prompt:
            prompt = "Generate an image based on this reference image"

        try:
            req_obj = rt.ImageRequest(
                prompt=prompt,
                model=model,
                size=size,
                aspect_ratio=aspect_ratio,
                response_format=response_format,
                timeout=timeout,
                images=ref_image_data,
                **{"async": async_mode},
            )
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        ref_image_data = await asyncio.to_thread(_prepare_reference_images, ref_image_data)
        full_prompt = rt.build_image_prompt(req_obj, rt._reference_kinds(ref_image_data))
        gen_timeout = timeout or rt.CFG.image_timeout
        if req_obj.async_:
            return _queue_image(req_obj, full_prompt, ref_image_data)
        try:
            res, _acc = await asyncio.to_thread(
                rt._run_generation, full_prompt, "image", gen_timeout, reference_images=ref_image_data
            )
        except rt.MuseAuthError as exc:
            raise HTTPException(401, str(exc)) from exc
        except rt.MuseGenerationError as exc:
            raise HTTPException(502, str(exc)) from exc

        return _image_response(req_obj, res)

    @router.post("/v1/videos")
    @router.post("/v1/videos/generations")
    async def create_video(req: rt.VideoRequest, _=Depends(rt.auth)):
        pending = sum(
            1 for t in rt.store.list_tasks(50)
            if t.get("kind") == "video" and t.get("status") in ("queued", "processing")
        )
        if pending >= 16:
            raise HTTPException(429, "Too many queued/running video tasks; please retry after some finish")
        ref_images = await asyncio.to_thread(_prepare_reference_images, rt._video_references(req))
        prompt = rt.build_video_prompt(req, rt._reference_kinds(ref_images))
        timeout = req.timeout or rt.CFG.video_timeout
        task = rt.store.create_task("video", req.prompt)
        rt.store.update_task(task["id"], api_prompt=prompt, queue_elapsed=0.0, progress=10)

        def worker():
            timing = TaskTiming(rt.store, task["id"])

            def _on_acquired():
                timing.acquired()
                rt.store.update_task(task["id"], progress=15)

            try:
                def prog_cb(p):
                    rt.store.update_task(task["id"], progress=p)

                res, acc_id = rt._run_generation(
                    prompt, "video", timeout, on_progress=prog_cb,
                    reference_images=ref_images, on_acquired=_on_acquired,
                    on_account=timing.account, on_queue=timing.queued, on_error=timing.error,
                )
                vurl = rt.media_url(res["filename"])
                rt.store.update_task(
                    task["id"],
                    status="completed",
                    progress=100,
                    account=acc_id,
                    **timing.finish(),
                    url=vurl,
                    video={"url": vurl},
                    result={
                        "url": vurl,
                        "filename": res["filename"],
                        "bytes": res["size"],
                        "kind": res["kind"],
                    },
                )
            except Exception as exc:  # noqa: BLE001
                rt.store.update_task(task["id"], status="failed", **timing.finish(), error=str(exc))

        threading.Thread(target=worker, daemon=True).start()
        return {
            "id": task["id"],
            "task_id": task["id"],
            "object": "video.task",
            "status": "queued",
            "progress": 10,
            "created_at": task["created_at"],
        }

    @router.get("/v1/videos/{task_id}")
    @router.get("/v1/videos/generations/{task_id}")
    def get_video(task_id: str, _=Depends(rt.auth)):
        t = rt.store.get_task(task_id)
        if not t:
            raise HTTPException(404, "Task not found")
        out = dict(t)
        status = out.get("status")
        if status in ("succeeded", "success", "done"):
            out["status"] = "completed"
        if out.get("status") == "completed":
            out["progress"] = 100
        elif out.get("status") == "processing":
            out["progress"] = max(out.get("progress", 0) or 0, 15)
        vurl = out.get("url")
        if not vurl and isinstance(out.get("result"), dict):
            vurl = out["result"].get("url")
        if vurl:
            out["url"] = vurl
            if "video" not in out:
                out["video"] = {"url": vurl}
        return out

    @router.get("/v1/videos/{task_id}/content")
    @router.head("/v1/videos/{task_id}/content")
    def get_video_content(task_id: str, _=Depends(rt.auth)):
        """OpenAI Videos 兼容取片：把任务结果作为 video/mp4 流返回。"""
        t = rt.store.get_task(task_id)
        if not t:
            raise HTTPException(404, "Task not found")
        if t.get("kind") and t.get("kind") != "video":
            raise HTTPException(404, "This task is not a video task")
        result = t.get("result") if isinstance(t.get("result"), dict) else {}
        url = t.get("url") or result.get("url") or ""
        name = result.get("filename") or os.path.basename(str(url).split("?", 1)[0])
        name = os.path.basename(str(name or ""))
        if not name:
            raise HTTPException(404, "No video file is available for this task yet")
        path = os.path.join(rt.CFG.media_dir, name)
        if os.path.islink(path) or not os.path.isfile(path):
            raise HTTPException(404, "File not found")
        return FileResponse(
            path,
            media_type="video/mp4",
            filename=name,
            headers={"Cache-Control": "private, no-store"},
        )

    @router.get("/v1/media/{name}")
    def get_media(name: str):
        if "/" in name or "\\" in name or ".." in name:
            raise HTTPException(400, "Invalid filename")
        p = os.path.join(rt.CFG.media_dir, name)
        if os.path.islink(p) or not os.path.isfile(p):
            raise HTTPException(404, "File not found")
        return FileResponse(p)

    @router.get("/v1/media/{name}/thumbnail")
    def get_media_thumbnail(name: str):
        try:
            path = video_thumbnail(rt.CFG.media_dir, os.path.join(rt.CFG.data_dir, "thumbnails"), name)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except FileNotFoundError:
            raise HTTPException(404, "File not found")
        except ThumbnailUnavailable:
            raise HTTPException(503, "Video thumbnail is temporarily unavailable")
        return FileResponse(
            path,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    def _clear_media_thumbnail(name: str):
        try:
            clear_thumbnail(os.path.join(rt.CFG.data_dir, "thumbnails"), name)
        except OSError:
            rt.log.warning("Could not remove cached thumbnail for %s", name)

    exports = {
        "_image_response": _image_response,
        "_generic_upload_mime": _generic_upload_mime,
        "_prepare_reference_images": _prepare_reference_images,
        "_queue_image": _queue_image,
        "_clear_media_thumbnail": _clear_media_thumbnail,
        "create_image_task": create_image_task,
        "get_image_task": get_image_task,
        "images_generations": images_generations,
        "images_edits": images_edits,
        "create_video": create_video,
        "get_video": get_video,
        "get_video_content": get_video_content,
        "get_media": get_media,
        "get_media_thumbnail": get_media_thumbnail,
    }
    return router, exports
