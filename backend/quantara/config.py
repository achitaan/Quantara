from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

# Only the integrated application's root config, never a prototype's backend/.env.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DEFAULT_ORIGINS = "http://localhost:3100,http://127.0.0.1:3100"


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./runtime/quantara.db")
    runtime: Path = Path(os.getenv("RUNTIME_DIR", "runtime")).resolve()
    llm_provider: str = os.getenv("LLM_PROVIDER", "ollama")
    llm_model: str = os.getenv("LLM_MODEL", "qwen3.5:4b")
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "180"))
    llm_context: int = int(os.getenv("OLLAMA_CONTEXT_LENGTH", "16384"))
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "600"))
    llm_keep_alive: str = os.getenv("LLM_KEEP_ALIVE", "30m")
    # Global switch for the model's visible reasoning. "false" turns it off for every account,
    # whatever the per-account show_reasoning setting says.
    llm_think: bool = os.getenv("LLM_THINK", "true").lower() == "true"
    # Thinking budget in tokens, on top of LLM_MAX_TOKENS (which stays the answer's own budget).
    # Ollama has no native thinking budget for this model, so Quantara enforces it while streaming.
    llm_think_tokens: int = int(os.getenv("LLM_THINK_TOKENS", "400"))
    # Deep research mode: a larger thinking budget (tokens) for questions that ask for a thorough study.
    llm_deep_think_tokens: int = int(os.getenv("LLM_DEEP_THINK_TOKENS", "1200"))
    # Device for reinforcement-learning training: "auto" (CUDA when PyTorch sees one), "cpu" or "cuda".
    rl_device: str = os.getenv("RL_DEVICE", "auto")
    ollama_url: str = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
    embedding_model: str = os.getenv(
        "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
    )
    demo_mode: bool = os.getenv("DEMO_MODE", "true").lower() == "true"
    task_backend: str = os.getenv("TASK_BACKEND", "local")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    cookie_secure: bool = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    # Opt-in, single-user machines only: signs a loopback client in as TEAM_USERNAME.
    auto_login: bool = os.getenv("AUTO_LOGIN", "false").lower() == "true"
    # Compose sets its own ALLOWED_ORIGINS (port 3000). The native default covers the
    # documented dev server on 3100 only: another local app on a common port such as 3000
    # is same-site with the API, so listing it would let that app make writes and trigger
    # AUTO_LOGIN with the owner's session.
    origins: tuple[str, ...] = tuple(
        os.getenv("ALLOWED_ORIGINS", DEFAULT_ORIGINS).split(",")
    )
    # Interactive Brokers Client Portal Gateway, which runs on this machine. Only loopback
    # addresses are accepted (see broker_ibkr.validate_gateway_url).
    ibkr_gateway_url: str = os.getenv("IBKR_GATEWAY_URL", "https://127.0.0.1:5000/v1/api")
    # The gateway ships with a self-signed certificate on loopback, so verification is off by default.
    ibkr_verify_ssl: bool = os.getenv("IBKR_VERIFY_SSL", "false").lower() == "true"
    # Must be "true" before any order can be sent to a live (U.../F...) account.
    ibkr_live_enabled: bool = os.getenv("IBKR_LIVE_ENABLED", "false").lower() == "true"


settings = Settings()
# Keep downloaded research weights beside other local runtime data.
os.environ.setdefault("HF_HOME", str(settings.runtime / "huggingface"))
