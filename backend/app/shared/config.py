"""全局配置：只从环境变量/.env 读取（契约 12.1 —— 禁止硬编码 localhost）。"""
import os
from pathlib import Path
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[2]   # backend/
ROOT_DIR = BACKEND_DIR.parent                        # 仓库根

# backend/.env 优先，其次仓库根 .env
load_dotenv(BACKEND_DIR / ".env")
load_dotenv(ROOT_DIR / ".env")


def _bool(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


class Settings:
    JWT_SECRET: str = os.getenv("JWT_SECRET", "dev-secret-change-me")
    # 文件下载签名独立密钥：与 JWT 分离，轮换时不会让所有人掉线
    FILE_SIGN_SECRET: str = os.getenv("FILE_SIGN_SECRET", "") or os.getenv("JWT_SECRET", "dev-secret-change-me")
    JWT_ALGORITHM = "HS256"
    JWT_EXPIRE_HOURS: int = int(os.getenv("JWT_EXPIRE_HOURS", "12"))

    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]

    DB_PATH: str = os.getenv("DB_PATH") or str(BACKEND_DIR / "data" / "app.db")
    UPLOAD_DIR: Path = BACKEND_DIR / "data" / "uploads"

    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    BAIDU_API_KEY: str = os.getenv("BAIDU_API_KEY", "")
    BAIDU_SECRET_KEY: str = os.getenv("BAIDU_SECRET_KEY", "")

    # Mock 开关（.env.example 有说明）
    MOCK_WS: bool = _bool("MOCK_WS", "1")
    MOCK_LLM: bool = _bool("MOCK_LLM", "1")
    MOCK_OCR: bool = _bool("MOCK_OCR", "1")

    # 超时（契约 9.4）
    TRADE_TIMEOUT: float = float(os.getenv("TRADE_TIMEOUT", "5"))       # C→B
    LLM_FIRST_TOKEN_TIMEOUT: float = 30.0
    LLM_TOTAL_TIMEOUT: float = 120.0
    OCR_TIMEOUT: float = 10.0

    def ws_url(self, path: str) -> str:
        base = self.PUBLIC_BASE_URL.replace("https://", "wss://").replace("http://", "ws://")
        return base + path

    def public_url(self, path: str) -> str:
        return self.PUBLIC_BASE_URL + path


settings = Settings()


# ---------- 启动自检：弱密钥直接拒绝启动（契约：任何人可伪造令牌等同没有鉴权） ----------
_WEAK_SECRETS = {"", "dev-secret-change-me", "secret", "changeme", "123456"}


def check_secrets() -> None:
    secret = (settings.JWT_SECRET or "").strip()
    if secret not in _WEAK_SECRETS and len(secret) >= 32:
        return
    if _bool("ALLOW_WEAK_JWT", "0"):
        print("[WARN] ALLOW_WEAK_JWT=1，正在使用弱 JWT_SECRET，仅限本机调试！", flush=True)
        return
    raise RuntimeError(
        "JWT_SECRET 未设置或过弱（需 >=32 字符随机串，如 python -c \"import secrets;print(secrets.token_hex(32))\"）。"
        "请在 backend/.env 配置；本机临时调试可设 ALLOW_WEAK_JWT=1。"
    )
