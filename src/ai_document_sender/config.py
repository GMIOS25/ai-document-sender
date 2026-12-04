"""Explicit environment configuration; importing does not load secrets."""
from dataclasses import dataclass, field
from pathlib import Path
import os
import ipaddress
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]


def _parse_bool(value: str | bool) -> bool:
    if isinstance(value, bool):
        return value
    norm = value.strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean setting value: {value!r}")


@dataclass(frozen=True)
class Settings:
    lookup_db: Path = ROOT / "resources/data/lookup.db"
    tenants_dir: Path = ROOT / "resources/tenants"
    default_tenant: str = "vpub"
    policy_path: Path = ROOT / "resources/policies/recipient_aliases.v1.json"
    runtime_dir: Path = ROOT / "var"
    host: str = "127.0.0.1"
    port: int = 8001
    api_key: str = field(default="",repr=False)
    provider_mode: str = "offline"
    openrouter_api_key: str = field(default="",repr=False)
    openrouter_text_model: str = ""
    openrouter_vision_model: str = ""
    openrouter_url: str = "https://openrouter.ai/api/v1"
    provider_timeout_seconds: float = 60
    provider_max_retries: int = 2
    provider_schema_mode: str = "auto"
    provider_reasoning: str = "off"
    provider_max_tokens: int = 2048
    provider_compact_input: bool = True
    llm_gate: bool = False
    max_file_bytes: int = 20 * 1024 * 1024
    max_pages: int = 100
    max_vision_pages: int = 6
    poppler_path: str | None = None
    ocr_backend: str = "disabled"
    ocr_device: str = "auto"
    ocr_batch_size: int = 16
    ocr_weights: Path = ROOT / "var/models/vgg_seq2seq.pth"
    lease_seconds: int = 300
    max_pending_jobs: int = 32
    retention_days: int = 7
    worker_poll_seconds: float = 0.25
    worker_enabled: bool = True

    @property
    def runtime_db(self) -> Path:
        return self.runtime_dir / "runtime.sqlite"

    def validate(self):
        try:
            loopback = ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            loopback = self.host.lower() == "localhost"
        if not loopback and not self.api_key:
            raise ValueError("Non-loopback binding requires SENDER_API_KEY")
        if self.provider_mode not in {"offline", "cloud"}:
            raise ValueError("SENDER_PROVIDER_MODE must be offline or cloud")
        if min(self.max_file_bytes, self.max_pages, self.max_pending_jobs, self.lease_seconds, self.retention_days) <= 0:
            raise ValueError("Limits must be positive")
        if self.provider_timeout_seconds <= 0 or self.provider_max_retries < 0 or self.max_vision_pages < 0:
            raise ValueError("Provider limits must be bounded positive values")
        if self.provider_schema_mode not in {"auto", "response_format", "prompt"}:
            raise ValueError("SENDER_PROVIDER_SCHEMA_MODE must be auto, response_format or prompt")
        if self.provider_reasoning not in {"auto", "off", "none", "minimal", "low", "medium", "high"}:
            raise ValueError("SENDER_PROVIDER_REASONING must be auto, off, none, minimal, low, medium or high")
        if not 128 <= self.provider_max_tokens <= 32768:
            raise ValueError("SENDER_PROVIDER_MAX_TOKENS must be between 128 and 32768")
        if self.ocr_backend not in {"disabled", "vietocr"}:
            raise ValueError("SENDER_OCR_BACKEND must be disabled or vietocr")
        if self.ocr_device not in {"auto", "cpu", "cuda", "cuda:0"}:
            raise ValueError("SENDER_OCR_DEVICE must be auto, cpu, cuda or cuda:0")
        if not 1 <= self.ocr_batch_size <= 64:
            raise ValueError("SENDER_OCR_BATCH_SIZE must be between 1 and 64")
        return self

    @classmethod
    def from_env(cls, env_file: Path | None = None):
        # Local .env is read only on explicit startup, never on import. Process wins.
        values = {}
        path = env_file or ROOT / ".env"
        if path.exists():
            # Parse quoting/comments without evaluating $ variables or shell text.
            values.update(dotenv_values(path,encoding="utf-8-sig",interpolate=False))
        values.update(os.environ)
        mapping = {
            "lookup_db": ("SENDER_LOOKUP_DB", Path), "tenants_dir": ("SENDER_TENANTS_DIR", Path),
            "default_tenant": ("SENDER_DEFAULT_TENANT", str), "policy_path": ("SENDER_POLICY_PATH", Path),
            "runtime_dir": ("SENDER_RUNTIME_DIR", Path), "host": ("SENDER_HOST", str), "port": ("SENDER_PORT", int),
            "api_key": ("SENDER_API_KEY", str), "provider_mode": ("SENDER_PROVIDER_MODE", str),
            "openrouter_api_key": ("OPENROUTER_API_KEY", str), "openrouter_text_model": ("OPENROUTER_TEXT_MODEL", str),
            "openrouter_vision_model": ("OPENROUTER_VISION_MODEL", str), "openrouter_url": ("OPENROUTER_URL", str),
            "provider_timeout_seconds": ("SENDER_PROVIDER_TIMEOUT_SECONDS", float),
            "provider_max_retries": ("SENDER_PROVIDER_MAX_RETRIES", int),
            "provider_schema_mode": ("SENDER_PROVIDER_SCHEMA_MODE", lambda v: v.strip().lower()),
            "provider_reasoning": ("SENDER_PROVIDER_REASONING", lambda v: v.strip().lower()),
            "provider_max_tokens": ("SENDER_PROVIDER_MAX_TOKENS", int),
            "provider_compact_input": ("SENDER_PROVIDER_COMPACT_INPUT", _parse_bool),
            "llm_gate": ("SENDER_LLM_GATE", _parse_bool),
            "max_file_bytes": ("SENDER_MAX_FILE_BYTES", int),
            "max_pages": ("SENDER_MAX_PAGES", int), "max_vision_pages": ("SENDER_MAX_VISION_PAGES", int),
            "poppler_path": ("SENDER_POPPLER_PATH", str), "lease_seconds": ("SENDER_LEASE_SECONDS", int),
            "ocr_backend": ("SENDER_OCR_BACKEND", str), "ocr_device": ("SENDER_OCR_DEVICE", str),
            "ocr_batch_size": ("SENDER_OCR_BATCH_SIZE", int), "ocr_weights": ("SENDER_OCR_WEIGHTS", Path),
            "max_pending_jobs": ("SENDER_MAX_PENDING_JOBS", int), "retention_days": ("SENDER_RETENTION_DAYS", int),
        }
        kwargs = {field: cast(values[key]) for field, (key, cast) in mapping.items() if values.get(key)}
        # Support GROQ_* env keys and auto-route gsk_ keys to Groq's OpenAI-compatible endpoint.
        if not kwargs.get("openrouter_api_key") and values.get("GROQ_API_KEY"):
            kwargs["openrouter_api_key"] = str(values["GROQ_API_KEY"]).strip()
        elif values.get("GROQ_API_KEY") and str(values.get("GROQ_API_KEY")).strip().startswith("gsk_"):
            kwargs["openrouter_api_key"] = str(values["GROQ_API_KEY"]).strip()
        if values.get("GROQ_TEXT_MODEL") and not values.get("OPENROUTER_TEXT_MODEL"):
            kwargs["openrouter_text_model"] = str(values["GROQ_TEXT_MODEL"]).strip()
        if values.get("GROQ_VISION_MODEL") and not values.get("OPENROUTER_VISION_MODEL"):
            kwargs["openrouter_vision_model"] = str(values["GROQ_VISION_MODEL"]).strip()
        if values.get("GROQ_URL") and not values.get("OPENROUTER_URL"):
            kwargs["openrouter_url"] = str(values["GROQ_URL"]).strip()
        url_val = kwargs.get("openrouter_url", cls.openrouter_url)
        api_key_val = kwargs.get("openrouter_api_key", "")
        if api_key_val.startswith("gsk_") and url_val.rstrip("/") == "https://openrouter.ai/api/v1":
            kwargs["openrouter_url"] = "https://api.groq.com/openai/v1"
            url_val = kwargs["openrouter_url"]
        is_groq = "groq.com" in url_val.lower() or ("openrouter.ai" in url_val.lower() and api_key_val.startswith("gsk_"))
        if is_groq:
            for mfield in ("openrouter_text_model", "openrouter_vision_model"):
                mval = kwargs.get(mfield, "").strip()
                if mval.lower() in {"qwen 3.8 27b", "qwen3.8-27b", "qwen-3.8-27b", "qwen/qwen3.8-27b:free"}:
                    kwargs[mfield] = "qwen/qwen3.8-27b"
        for name in ("lookup_db", "tenants_dir", "policy_path", "runtime_dir", "ocr_weights"):
            if name in kwargs and not kwargs[name].is_absolute():
                kwargs[name] = (ROOT / kwargs[name]).resolve()
        return cls(**kwargs).validate()
