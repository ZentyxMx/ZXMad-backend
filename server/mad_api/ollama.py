"""What the own GPU server's Ollama really has (MAD 3.0, Model Health): installed tags, the
capabilities Ollama reports for each (`tools`, `completion`, `embedding`, `thinking`, `vision`),
size and quantization, and which are loaded now with their VRAM. Read-only: it never pulls,
loads or unloads a model. `MAD_OLLAMA_URL` turns it on (the native API, e.g. http://ollama:11434).
"""

from __future__ import annotations

from typing import Any

import httpx


async def inventory(http: httpx.AsyncClient, url: str, timeout: float = 5.0) -> dict[str, Any]:
    try:
        tags = await http.get(f"{url}/api/tags", timeout=timeout)
        loaded = await http.get(f"{url}/api/ps", timeout=timeout)
        tags.raise_for_status()
        loaded.raise_for_status()
        models = tags.json().get("models", [])
        running = {m.get("name"): m for m in loaded.json().get("models", [])}
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        return {"reachable": False, "error": type(e).__name__, "models": {}}
    out: dict[str, Any] = {}
    for m in models:
        name = m.get("name")
        if not isinstance(name, str):
            continue
        details = m.get("details") or {}
        live = running.get(name) or {}
        out[name] = {
            "capabilities": list(m.get("capabilities") or []),
            "parameterSize": details.get("parameter_size"),
            "quantization": details.get("quantization_level"),
            "sizeGB": round((m.get("size") or 0) / 1e9, 2),
            "loaded": bool(live),
            "vramGB": round((live.get("size_vram") or 0) / 1e9, 2) if live else 0.0,
        }
    return {"reachable": True, "models": out}
