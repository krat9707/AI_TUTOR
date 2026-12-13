"""Parse PDFs with Baidu AI Studio and the optional LlamaParse fallback."""

import base64
import json
import logging
import os
import re
import time

import httpx

from .ai.provider_events import fallback, provider_call
from .ocr_assets import OCRAssets

log = logging.getLogger(__name__)
_LLAMA_PARSE_URL = "https://api.cloud.llamaindex.ai/api/v2/parse"
_PADDLE_JOBS_URL = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
_IMAGE_MARKUP = re.compile(r"!\[[^\]]*\]\([^\n)]*\)|<[^>]+>")
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _paddle_job_data(response: httpx.Response) -> dict:
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        raise ValueError(f"AI Studio returned API code {payload.get('code')}")
    return payload["data"]


def _paddle_pages(path: str, token: str) -> list[dict]:
    deadline = time.monotonic() + 180
    model = os.getenv("PADDLEOCR_MODEL", "").strip() or "PP-StructureV3"
    auth = {"Authorization": f"Bearer {token}"}
    with httpx.Client() as client:
        with open(path, "rb") as pdf:
            response = client.post(_PADDLE_JOBS_URL, headers=auth, data={"model": model},
                                   files={"file": ("document.pdf", pdf, "application/pdf")}, timeout=30)
        job_id = _paddle_job_data(response)["jobId"]
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("Invalid AI Studio job ID")
        while (remaining := deadline - time.monotonic()) > 0:
            response = client.get(f"{_PADDLE_JOBS_URL}/{job_id}", headers=auth, timeout=min(15, remaining))
            job = _paddle_job_data(response)
            if job["state"] == "done":
                with OCRAssets(deadline) as assets:
                    return _paddle_result_pages(assets, job["resultUrl"]["jsonUrl"])
            if job["state"] not in {"pending", "running"}:
                raise ValueError(f"AI Studio job ended with state {job['state']}")
            time.sleep(min(3, max(0, deadline - time.monotonic())))
    raise TimeoutError("AI Studio parsing timed out")


def _paddle_result_pages(assets: OCRAssets, url: str) -> list[dict]:
    pages = []
    for line in assets.result(url).splitlines():
        if not line.strip():
            continue
        for result in json.loads(line)["result"]["layoutParsingResults"]:
            markdown = result["markdown"]
            figures = []
            for name, image_url in (markdown.get("images") or {}).items():
                if assets.figures_exhausted:
                    break
                if image := assets.figure(image_url):
                    figures.append({"id": name, "image_base64": base64.b64encode(image).decode("ascii")})
            pages.append({"index": len(pages), "markdown": markdown.get("text") or "", "images": figures})
    return pages


def _add_llama_figures(result: dict, pages: dict[int, dict], assets: OCRAssets) -> None:
    metadata = result.get("images_content_metadata") or {}
    for image in metadata.get("images", []):
        if assets.figures_exhausted:
            break
        filename = image.get("filename") or ""
        page = pages.get(image.get("page_number"))
        if page is None and filename:
            matching_pages = [candidate for candidate in pages.values() if filename in candidate["markdown"]]
            if len(matching_pages) == 1:
                page = matching_pages[0]
        url = image.get("presigned_url") or ""
        if page is None:
            continue
        image_bytes = assets.figure(url)
        if not image_bytes:
            continue
        bbox = image.get("bbox") or {}
        page["images"].append({"id": filename or f"figure_{len(page['images'])}",
                               "image_base64": base64.b64encode(image_bytes).decode("ascii"),
                               "top_left_x": bbox.get("x"), "top_left_y": bbox.get("y"),
                               "width": bbox.get("w"), "height": bbox.get("h")})


def _llama_pages(path: str, api_key: str) -> list[dict]:
    deadline = time.monotonic() + 120
    config = {"tier": "cost_effective", "version": "latest",
              "output_options": {"images_to_save": ["layout"], "markdown": {"inline_images": True}}}
    with httpx.Client(headers={"Authorization": f"Bearer {api_key}"}) as client:
        with open(path, "rb") as pdf:
            response = client.post(f"{_LLAMA_PARSE_URL}/upload", timeout=30,
                                   files={"file": ("document.pdf", pdf, "application/pdf")},
                                   data={"configuration": json.dumps(config)})
        response.raise_for_status()
        job_id = response.json()["id"]
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("Invalid LlamaParse job ID")

        while (remaining := deadline - time.monotonic()) > 0:
            response = client.get(f"{_LLAMA_PARSE_URL}/{job_id}", timeout=min(15, remaining),
                                  params={"expand": "markdown,images_content_metadata"})
            response.raise_for_status()
            result = response.json()
            status = result["job"]["status"]
            if status == "COMPLETED":
                pages = {p["page_number"]: {"index": p["page_number"] - 1,
                                            "markdown": p.get("markdown") or "", "images": []}
                         for p in result["markdown"]["pages"] if p.get("success", True)}
                if result.get("images_content_metadata"):
                    with OCRAssets(deadline) as assets:
                        _add_llama_figures(result, pages, assets)
                return list(pages.values())
            if status not in {"PENDING", "RUNNING"}:
                raise ValueError(f"LlamaParse job ended with status {status}")
            time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise TimeoutError("LlamaParse job took too long")


def ocr_pdf(path: str) -> dict | None:
    engines = []
    if token := os.getenv("PADDLEOCR_ACCESS_TOKEN", "").strip():
        engines.append(("paddleocr", lambda pdf: _paddle_pages(pdf, token)))
    if api_key := os.getenv("LLAMA_CLOUD_API_KEY", "").strip():
        engines.append(("llamaparse", lambda pdf: _llama_pages(pdf, api_key)))

    figures_only = []
    for index, (name, parse) in enumerate(engines):
        try:
            with provider_call(name, "ocr") as measurement:
                pages = parse(path)
                for page in pages:
                    text = _IMAGE_MARKUP.sub("", page.get("markdown") or "")
                    if not any(character.isalnum() for character in text):
                        page["markdown"] = ""
                if any((page.get("markdown") or "").strip() for page in pages):
                    if index:
                        fallback("ocr", name)
                    return {"pages": pages}
                measurement.outcome = "error"
            if not figures_only and any(page.get("images") for page in pages):
                figures_only = pages
        except (OSError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            log.warning("%s OCR failed (%s)", name, type(exc).__name__)
    return {"pages": figures_only} if figures_only else None
