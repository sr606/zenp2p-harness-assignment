"""LLM client: calls the model and parses structured output.

Supports AWS Bedrock (via boto3), Azure OpenAI, and standard OpenAI.
Priority: AWS_ACCESS_KEY_ID > AZURE_OPENAI_ENDPOINT > LLM_API_KEY.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

PROMPT_DIR = Path(__file__).parent / "prompts"

PRICE_TABLE_INR_PER_1K = {
    "us.anthropic.claude-haiku-5-5": {"input": 0.084, "output": 0.42},
    "us.anthropic.claude-sonnet-5-5": {"input": 0.252, "output": 1.26},
    "us.anthropic.claude-haiku-4-5-20251001-v1:0": {"input": 0.067, "output": 0.336},
    "us.amazon.nova-micro-v1:0": {"input": 0.029, "output": 0.113},
    "us.amazon.nova-lite-v1:0": {"input": 0.050, "output": 0.201},
    "gpt-4o": {"input": 0.21, "output": 0.84},
    "gpt-4o-mini": {"input": 0.0126, "output": 0.0504},
}
DEFAULT_PRICE = {"input": 0.084, "output": 0.42}


def _cost_inr(model: str, tokens_in: int, tokens_out: int) -> float:
    prices = PRICE_TABLE_INR_PER_1K.get(model, DEFAULT_PRICE)
    return (tokens_in * prices["input"] + tokens_out * prices["output"]) / 1000


def _detect_provider() -> str:
    if os.environ.get("AWS_ACCESS_KEY_ID"):
        return "bedrock"
    if os.environ.get("AZURE_OPENAI_ENDPOINT"):
        return "azure"
    return "openai"


class LLMClient:
    def __init__(self):
        self.provider = _detect_provider()
        self.model = os.environ.get("LLM_MODEL", "us.anthropic.claude-haiku-5-5")

        if self.provider == "bedrock":
            import boto3
            self.bedrock = boto3.client(
                "bedrock-runtime",
                region_name=os.environ.get("AWS_REGION", "us-east-1"),
            )
        elif self.provider == "azure":
            import httpx
            endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
            deployment = os.environ.get("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", self.model)
            api_version = os.environ.get("AZURE_OPENAI_API_VERSION", "2024-08-01-preview")
            self.url = f"{endpoint}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
            self.api_key = os.environ["AZURE_OPENAI_API_KEY"]
            self.client = httpx.Client(timeout=60.0)
        else:
            import httpx
            base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
            self.url = f"{base}/chat/completions"
            self.api_key = os.environ["LLM_API_KEY"]
            self.client = httpx.Client(timeout=60.0)

    def extract_invoice(self, invoice_text: str) -> tuple[dict, int, int, float, float]:
        system_prompt = (PROMPT_DIR / "extract.txt").read_text()
        return self._call(system_prompt, invoice_text)

    def repair_extraction(self, invoice_text: str, errors: list[str], previous: str) -> tuple[dict, int, int, float, float]:
        system_prompt = (PROMPT_DIR / "extract.txt").read_text()
        user_msg = (
            f"INVOICE TEXT:\n{invoice_text}\n\n"
            f"YOUR PREVIOUS RESPONSE HAD ERRORS:\n{chr(10).join(errors)}\n\n"
            f"YOUR PREVIOUS RESPONSE:\n{previous}\n\n"
            "Fix the errors and respond with valid JSON only."
        )
        return self._call(system_prompt, user_msg)

    def _call(self, system: str, user: str) -> tuple[dict, int, int, float, float]:
        if self.provider == "bedrock":
            return self._call_bedrock(system, user)
        return self._call_openai(system, user)

    def _call_bedrock(self, system: str, user: str) -> tuple[dict, int, int, float, float]:
        t0 = time.time()
        last_err = None
        for attempt in range(4):
            try:
                resp = self.bedrock.converse(
                    modelId=self.model,
                    system=[{"text": system}],
                    messages=[{"role": "user", "content": [{"text": user}]}],
                    inferenceConfig={"maxTokens": 2000},
                )
                break
            except self.bedrock.exceptions.ThrottlingException:
                last_err = RuntimeError("Bedrock throttled after retries")
                time.sleep(2 ** attempt)
                continue
            except Exception as e:
                if "throttl" in str(e).lower() or "rate" in str(e).lower():
                    time.sleep(2 ** attempt)
                    last_err = e
                    continue
                raise
        else:
            raise last_err or RuntimeError("Bedrock call failed after retries")

        duration = time.time() - t0
        usage = resp.get("usage", {})
        tokens_in = usage.get("inputTokens", 0)
        tokens_out = usage.get("outputTokens", 0)
        cost = _cost_inr(self.model, tokens_in, tokens_out)

        content_blocks = resp["output"]["message"]["content"]
        content = ""
        for block in content_blocks:
            if "text" in block:
                content = block["text"].strip()
                break
        if not content:
            raise RuntimeError(f"No text in Bedrock response: {content_blocks}")
        if content.startswith("```"):
            lines = content.split("\n")
            content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        parsed = json.loads(content)
        return parsed, tokens_in, tokens_out, cost, duration

    def _call_openai(self, system: str, user: str) -> tuple[dict, int, int, float, float]:
        import httpx
        t0 = time.time()
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
        }
        if self.provider == "azure":
            headers = {"api-key": self.api_key, "Content-Type": "application/json"}
        else:
            headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        last_err = None
        data = None
        for attempt in range(4):
            try:
                resp = self.client.post(self.url, json=body, headers=headers)
                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", 2 ** attempt))
                    time.sleep(retry_after)
                    continue
                resp.raise_for_status()
                data = resp.json()
                break
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code == 429:
                    time.sleep(2 ** attempt)
                    continue
                raise
            except httpx.TimeoutException:
                if attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise
        if data is None:
            raise last_err or RuntimeError("LLM call failed after retries")
        duration = time.time() - t0

        usage = data.get("usage", {})
        tokens_in = usage.get("prompt_tokens", 0)
        tokens_out = usage.get("completion_tokens", 0)
        cost = _cost_inr(self.model, tokens_in, tokens_out)

        content = data["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            lines = content.split("\n")
            content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])

        parsed = json.loads(content)
        return parsed, tokens_in, tokens_out, cost, duration

    def close(self):
        if hasattr(self, "client"):
            self.client.close()
