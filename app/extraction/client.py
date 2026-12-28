"""Google GenAI client with request pacing, timeouts, and exponential backoff retries."""

from __future__ import annotations

import hashlib
import logging
import math
import random
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx
from google import genai
from google.genai import types
from google.genai.errors import APIError

from app.config import Settings
from app.schemas import ExtractionEvidence, LLMExtractionResult, LLMLineItem

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class ExtractionClientError(Exception):
    """Non-retryable extraction client failure."""


class TransientExtractionError(ExtractionClientError):
    """Retryable transient error (429 rate limit, 5xx, or timeout)."""


class GenAIClient(Protocol):
    """Minimal protocol implemented by GoogleGenAIClient and FakeGenAIClient."""

    def extract_invoice(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        images: list[tuple[bytes, str]] | None = None,
    ) -> LLMExtractionResult:
        """Send document content (with rules in system_instruction and optional images) and return structured data."""
        ...

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        output_dimensionality: int = 768,
    ) -> list[list[float]]:
        """Return L2-normalized embedding vectors for each input text."""
        ...


def _extract_retry_after(exc: Exception) -> float | None:
    """Inspect an APIError or wrapped HTTP response for a numeric Retry-After header."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if headers:
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if raw is not None:
            try:
                return max(0.0, float(raw))
            except ValueError:
                return None
    return None


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, APIError):
        code = getattr(exc, "code", None)
        if code in RETRYABLE_STATUS_CODES:
            return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status_code, int) and status_code in RETRYABLE_STATUS_CODES:
        return True
    return False


class GoogleGenAIClient:
    """Production Gemini client using google-genai with timeout, pacing, and retry backoff."""

    def __init__(
        self,
        settings: Settings,
        *,
        sdk_client: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        rand_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._settings = settings
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._rand = rand_fn
        self._last_request_at: float | None = None
        self._sdk_client = sdk_client

    def _get_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client
        if not self._settings.gemini_api_key.strip():
            raise ExtractionClientError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in .env to run Gemini extraction."
            )
        self._sdk_client = genai.Client(
            api_key=self._settings.gemini_api_key,
            http_options=types.HttpOptions(
                timeout=self._settings.gemini_timeout_seconds * 1000,
            ),
        )
        return self._sdk_client

    def _wait_for_pacing(self) -> None:
        delay = self._settings.gemini_request_delay_seconds
        if delay <= 0 or self._last_request_at is None:
            return
        elapsed = self._monotonic() - self._last_request_at
        remaining = delay - elapsed
        if remaining > 0:
            self._sleep(remaining)

    def _compute_backoff(self, attempt: int, exc: Exception) -> float:
        base = self._settings.gemini_backoff_base_seconds
        max_wait = self._settings.gemini_backoff_max_seconds
        cap = min(max_wait, base ** attempt)
        jittered = self._rand(0.5, 1.0) * cap
        retry_after = _extract_retry_after(exc)
        if retry_after is not None:
            return min(max_wait, max(retry_after, jittered))
        return jittered

    def extract_invoice(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        images: list[tuple[bytes, str]] | None = None,
    ) -> LLMExtractionResult:
        """Call Gemini structured output (text or multimodal vision) with retries on 429/5xx/timeouts."""
        client = self._get_client()
        max_retries = self._settings.gemini_max_retries
        last_exc: Exception | None = None

        use_vision = bool(images)
        model_name = (
            self._settings.effective_vision_model
            if use_vision
            else self._settings.gemini_model
        )
        if use_vision and images:
            contents: Any = [
                prompt,
                *[
                    types.Part.from_bytes(data=img_bytes, mime_type=mime_type)
                    for img_bytes, mime_type in images
                ],
            ]
        else:
            contents = prompt

        config_kwargs: dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_schema": LLMExtractionResult,
            "temperature": 0.0,
        }
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction

        for attempt in range(max_retries + 1):
            self._wait_for_pacing()
            self._last_request_at = self._monotonic()
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                return self._parse_response(response)
            except Exception as exc:
                last_exc = exc
                if not _is_retryable_error(exc):
                    raise ExtractionClientError(f"Gemini request failed: {exc}") from exc
                if attempt >= max_retries:
                    break
                wait_s = self._compute_backoff(attempt + 1, exc)
                logger.warning(
                    "Transient Gemini error on attempt %s/%s (%s); backing off %.2fs",
                    attempt + 1,
                    max_retries + 1,
                    exc,
                    wait_s,
                )
                self._sleep(wait_s)

        raise TransientExtractionError(
            f"Gemini request failed after {max_retries + 1} attempts: {last_exc}"
        ) from last_exc

    @staticmethod
    def _normalize_vector(values: list[float]) -> list[float]:
        norm = math.sqrt(sum(v * v for v in values))
        if norm <= 0.0:
            return [0.0 for _ in values]
        return [float(v / norm) for v in values]

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        output_dimensionality: int = 768,
    ) -> list[list[float]]:
        """Generate 768-dim L2-normalized embeddings via Gemini with pacing and retries."""
        if not texts:
            return []
        client = self._get_client()
        max_retries = self._settings.gemini_max_retries
        model_name = self._settings.gemini_embedding_model
        last_exc: Exception | None = None

        for attempt in range(max_retries + 1):
            self._wait_for_pacing()
            self._last_request_at = self._monotonic()
            try:
                response = client.models.embed_content(
                    model=model_name,
                    contents=texts,
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=output_dimensionality,
                    ),
                )
                embeddings = getattr(response, "embeddings", None) or []
                if len(embeddings) != len(texts):
                    raise ExtractionClientError(
                        f"Expected {len(texts)} embeddings from Gemini, got {len(embeddings)}."
                    )
                vectors: list[list[float]] = []
                for emb in embeddings:
                    vals = list(getattr(emb, "values", None) or [])
                    if len(vals) != output_dimensionality:
                        raise ExtractionClientError(
                            f"Expected {output_dimensionality}-dim embedding, got {len(vals)}."
                        )
                    vectors.append(self._normalize_vector(vals))
                return vectors
            except ExtractionClientError:
                raise
            except Exception as exc:
                last_exc = exc
                if not _is_retryable_error(exc):
                    raise ExtractionClientError(f"Gemini embedding request failed: {exc}") from exc
                if attempt >= max_retries:
                    break
                wait_s = self._compute_backoff(attempt + 1, exc)
                logger.warning(
                    "Transient Gemini embedding error on attempt %s/%s (%s); backing off %.2fs",
                    attempt + 1,
                    max_retries + 1,
                    exc,
                    wait_s,
                )
                self._sleep(wait_s)

        raise TransientExtractionError(
            f"Gemini embedding request failed after {max_retries + 1} attempts: {last_exc}"
        ) from last_exc

    @staticmethod
    def _parse_response(response: Any) -> LLMExtractionResult:
        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, LLMExtractionResult):
            return parsed
        if isinstance(parsed, dict):
            return LLMExtractionResult.model_validate(parsed)
        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise ExtractionClientError("Gemini returned an empty response payload.")
        return LLMExtractionResult.model_validate_json(raw_text)


class FakeGenAIClient:
    """Deterministic offline GenAI client for automated tests (zero network calls)."""

    def __init__(
        self,
        response: LLMExtractionResult | Callable[..., LLMExtractionResult] | None = None,
    ) -> None:
        self._response = response
        self.calls: list[str] = []
        self.system_instructions: list[str | None] = []
        self.vision_calls: list[int] = []
        self.embed_calls: list[tuple[list[str], str, int]] = []

    def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: str = "RETRIEVAL_DOCUMENT",
        output_dimensionality: int = 768,
    ) -> list[list[float]]:
        """Deterministic offline feature-hashing embeddings (zero network calls)."""
        self.embed_calls.append((list(texts), task_type, output_dimensionality))
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * output_dimensionality
            tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
            features: list[tuple[str, float]] = []
            for tok in tokens:
                features.append((f"w:{tok}", 2.0))
                if len(tok) >= 4:
                    features.append((f"p:{tok[:4]}", 1.0))
                    for i in range(len(tok) - 2):
                        features.append((f"g:{tok[i:i+3]}", 0.5))
            for feat, weight in features:
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                raw_int = int.from_bytes(digest, "big")
                idx = raw_int % output_dimensionality
                sign = 1.0 if ((raw_int >> 16) & 1) == 0 else -1.0
                vec[idx] += sign * weight
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0.0:
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors

    def extract_invoice(
        self,
        prompt: str,
        *,
        system_instruction: str | None = None,
        images: list[tuple[bytes, str]] | None = None,
    ) -> LLMExtractionResult:
        self.calls.append(prompt)
        self.system_instructions.append(system_instruction)
        if images:
            self.vision_calls.append(len(images))
        if callable(self._response):
            try:
                return self._response(
                    prompt,
                    system_instruction=system_instruction,
                    images=images,
                )
            except TypeError:
                try:
                    return self._response(prompt, images=images)
                except TypeError:
                    return self._response(prompt)
        if isinstance(self._response, LLMExtractionResult):
            return self._response
        return self._heuristic_extract(prompt)

    @staticmethod
    def _heuristic_extract(prompt: str) -> LLMExtractionResult:
        """Simple deterministic fallback parser for test prompts containing <document>."""
        blocks = re.findall(r"<document>\r?\n(.*?)\r?\n</document>", prompt, flags=re.DOTALL)
        doc_text = blocks[-1] if blocks else prompt
        lines = [line.strip() for line in doc_text.splitlines() if line.strip()]

        is_receipt = any("RECEIPT" in line.upper() for line in lines[:5])
        doc_type = "receipt" if is_receipt else "invoice"

        header_titles = {"TAX INVOICE", "INVOICE", "CASH RECEIPT", "SALES RECEIPT", "RECEIPT"}
        supplier: str | None = None
        for line in lines[:5]:
            if line.upper() not in header_titles and ":" not in line:
                supplier = line
                break

        inv_match = re.search(
            r"(?:Invoice|Receipt)\s*(?:No\.?|Number|#)\s*[:#-]?\s*([A-Z0-9-]+)",
            doc_text,
            flags=re.IGNORECASE,
        )
        date_match = re.search(r"Date\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", doc_text, flags=re.IGNORECASE)
        customer_match = re.search(r"Bill\s*To\s*:\s*(.+)", doc_text, flags=re.IGNORECASE)
        currency_match = re.search(r"Currency\s*:\s*([A-Z]{3})", doc_text, flags=re.IGNORECASE)
        subtotal_match = re.search(r"Subtotal\s*:\s*[^\d-]*([0-9,]+\.[0-9]{2})", doc_text, flags=re.IGNORECASE)
        tax_match = re.search(r"Tax(?:\s*\([^)]+\))?\s*:\s*[^\d-]*([0-9,]+\.[0-9]{2})", doc_text, flags=re.IGNORECASE)
        discount_match = re.search(r"Discount\s*:\s*-?[^\d-]*([0-9,]+\.[0-9]{2})", doc_text, flags=re.IGNORECASE)
        shipping_match = re.search(r"Shipping\s*:\s*[^\d-]*([0-9,]+\.[0-9]{2})", doc_text, flags=re.IGNORECASE)
        total_match = re.search(
            r"(?m)^(?:Grand\s*Total|Total\s*Due|Total\s*Paid|Total)\s*:\s*[^\d-]*([0-9,]+\.[0-9]{2})",
            doc_text,
            flags=re.IGNORECASE,
        )

        currency: str | None = currency_match.group(1).upper() if currency_match else None
        if currency is None:
            if "USD" in doc_text or "$" in doc_text:
                currency = "USD"
            elif "EUR" in doc_text or "€" in doc_text:
                currency = "EUR"
            elif "GBP" in doc_text or "£" in doc_text:
                currency = "GBP"

        def clean_num(m: re.Match[str] | None) -> str | None:
            return m.group(1).replace(",", "") if m else None

        line_items: list[LLMLineItem] = []
        for line in lines:
            item_match = re.match(
                r"^(.+?)\s+(\d+(?:\.\d+)?)\s+(?:[$€£])?([0-9,]+\.[0-9]{2})\s+(?:[$€£])?([0-9,]+\.[0-9]{2})$",
                line,
            )
            if item_match:
                line_items.append(
                    LLMLineItem(
                        description=item_match.group(1).strip(),
                        quantity=item_match.group(2),
                        unit_price=item_match.group(3).replace(",", ""),
                        amount=item_match.group(4).replace(",", ""),
                    )
                )

        inv_num = inv_match.group(1).strip() if inv_match else None
        inv_date = date_match.group(1).strip() if date_match else None
        customer = customer_match.group(1).strip() if customer_match else None

        return LLMExtractionResult(
            document_type=doc_type,
            invoice_number=inv_num,
            invoice_date=inv_date,
            invoice_date_raw=inv_date,
            supplier_name=supplier,
            customer_name=customer,
            subtotal=clean_num(subtotal_match),
            tax=clean_num(tax_match),
            discount=clean_num(discount_match),
            shipping=clean_num(shipping_match),
            total=clean_num(total_match),
            currency=currency,
            line_items=line_items,
            evidence=ExtractionEvidence(
                document_type=lines[0] if lines else None,
                invoice_number=inv_match.group(0) if inv_match else None,
                invoice_date=date_match.group(0) if date_match else None,
                supplier_name=supplier,
                customer_name=customer_match.group(0) if customer_match else None,
                total=total_match.group(0) if total_match else None,
            ),
            uncertain_fields=[],
        )
