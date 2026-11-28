#!/usr/bin/env python3
"""Automated multi-LLM, multi-app artifact generator for the IST protocol.

Supports OpenAI-compatible endpoints (OpenAI, OpenRouter, Ollama, vLLM)
via OPENAI_API_KEY / OPENROUTER_API_KEY / OLLAMA_BASE_URL.
"""

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

FILE_BLOCK_RE = re.compile(
    r"===\s*FILE:\s*([^\n=]+?)\s*===\s*```[^\n]*\n(.*?)```",
    re.DOTALL,
)


def call_openai_compatible(base_url: str, api_key: str, model: str, prompt: str) -> str:
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for attempt in range(6):
        try:
            req = urllib.request.Request(f"{base_url.rstrip('/')}/chat/completions", data=payload, headers=headers)
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"].get("content") or ""
            if content.strip():
                time.sleep(3)
                return content
        except urllib.error.HTTPError as exc:
            if attempt == 5:
                raise exc
            wait_s = 65 if exc.code == 429 else 10 * (attempt + 1)
            ra = exc.headers.get("Retry-After") if exc.headers else None
            if ra and ra.isdigit():
                wait_s = max(wait_s, int(ra) + 2)
            print(f"  HTTP {exc.code}, waiting {wait_s}s...")
            time.sleep(wait_s)
        except Exception as exc:
            if attempt == 5:
                raise exc
            time.sleep(10 * (attempt + 1))
    return ""


def save_generated_files(raw_text: str, out_dir: Path) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "raw_response.md").write_text(raw_text, encoding="utf-8")
    saved = []
    for rel_path, content in FILE_BLOCK_RE.findall(raw_text):
        clean_rel = Path(rel_path.strip().lstrip("/"))
        if ".." in clean_rel.parts:
            continue
        target = out_dir / clean_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.rstrip() + "\n", encoding="utf-8")
        saved.append(str(clean_rel))
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate multi-LLM x multi-app DevSecOps artifacts.")
    parser.add_argument("--specs", default="experiment/specs/apps.json")
    parser.add_argument("--models", nargs="+", required=True, help="Model IDs (e.g. gpt-4o anthropic/claude-3.5-sonnet)")
    parser.add_argument("--runs", type=int, default=5, help="Independent runs per (model, app, condition)")
    parser.add_argument("--base-url", default=os.environ.get("LLM_BASE_URL", "https://openrouter.ai/api/v1"))
    parser.add_argument("--api-key", default=os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY", ""))
    parser.add_argument("--out-root", default="experiment/runs")
    args = parser.parse_args()

    if not args.api_key and "localhost" not in args.base_url and "127.0.0.1" not in args.base_url:
        raise SystemExit("ERROR: Set OPENROUTER_API_KEY or OPENAI_API_KEY (or use local Ollama --base-url).")

    cfg = json.loads(Path(args.specs).read_text(encoding="utf-8"))
    for model in args.models:
        safe_model = model.replace("/", "__")
        for app_id, app_info in cfg["apps"].items():
            for cond in ("C1", "C2"):
                prompt = cfg["prompts"][cond].format(spec=app_info["spec"])
                prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
                for run_idx in range(1, args.runs + 1):
                    run_dir = Path(args.out_root) / safe_model / app_id / cond / f"run_{run_idx}"
                    if (run_dir / "metadata.json").exists():
                        print(f"SKIP existing {run_dir}")
                        continue
                    print(f"Generating {safe_model} | {app_id} | {cond} | run {run_idx}/{args.runs}...")
                    t0 = time.time()
                    raw = call_openai_compatible(args.base_url, args.api_key, model, prompt)
                    elapsed = round(time.time() - t0, 2)
                    files = save_generated_files(raw, run_dir)
                    meta = {
                        "model": model,
                        "app": app_id,
                        "condition": cond,
                        "run": run_idx,
                        "prompt_sha256": prompt_hash,
                        "elapsed_s": elapsed,
                        "files": files,
                    }
                    (run_dir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
