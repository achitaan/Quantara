"""Probe the installed local model using synthetic history. Emits JSON for each profile."""

import argparse
import json
import time

import httpx


def qualify(url, model, window, timeout, repeats):
    for trial in range(repeats):
        # Unique numbered records defeat prefix caching between profiles and trials.
        history = "The reference project is LARCH.\n" + "\n".join(
            f"Observation {i} in batch {window}-{trial} recorded a blue sample."
            for i in range(window // 23)
        )
        body = {
            "model": model,
            "stream": True,
            "think": False,
            "options": {"num_ctx": window, "num_predict": 32, "temperature": 0},
            "messages": [
                {
                    "role": "user",
                    "content": history
                    + "\nReturn only the reference project name given at the beginning.",
                }
            ],
        }
        started = time.monotonic()
        first, answer, final = None, "", {}
        try:
            with httpx.stream(
                "POST", url + "/api/chat", json=body, timeout=timeout, trust_env=False
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if time.monotonic() - started > timeout:
                        raise TimeoutError("profile exceeded deadline")
                    chunk = json.loads(line)
                    delta = chunk.get("message", {}).get("content", "")
                    if delta and first is None:
                        first = time.monotonic() - started
                    answer += delta
                    if chunk.get("done"):
                        final = chunk
            loaded = httpx.get(url + "/api/ps", trust_env=False).json()["models"]
            state = next((m for m in loaded if m["name"] == model), {})
            count = final.get("prompt_eval_count", 0)
            print(
                json.dumps(
                    {
                        "window": window,
                        "trial": trial,
                        "prompt_tokens": count,
                        "first_token_s": first,
                        "elapsed_s": time.monotonic() - started,
                        "resident_bytes": state.get("size"),
                        "gpu_bytes": state.get("size_vram"),
                        "passed": answer.strip().upper().strip(".*") == "LARCH"
                        and window * 0.5 < count < window
                        and state.get("context_length") == window,
                    }
                ),
                flush=True,
            )
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            print(
                json.dumps(
                    {
                        "window": window,
                        "trial": trial,
                        "passed": False,
                        "error": str(exc),
                    }
                ),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3.5:4b")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    for profile in (8192, 16384, 32768):
        qualify(args.url, args.model, profile, args.timeout, args.repeats)
