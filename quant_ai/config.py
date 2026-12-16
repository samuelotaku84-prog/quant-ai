"""Configuração central. Segredos SEMPRE via variáveis de ambiente / .env, nunca no código."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_prefix="QUANT_", extra="ignore")

    # --- Banco ---
    # Padrão: SQLite local (zero instalação). Para PostgreSQL, defina QUANT_DATABASE_URL no .env.
    database_url: str = f"sqlite:///{(ROOT / 'var' / 'quant_ai.db').as_posix()}"

    # --- Data lake ---
    lake_dir: Path = ROOT / "var" / "lake"
    log_dir: Path = ROOT / "var" / "logs"

    # --- Binance (somente endpoints públicos; não há chave porque não há execução) ---
    binance_rest_url: str = "https://fapi.binance.com"
    binance_ws_url: str = "wss://fstream.binance.com"
    binance_vision_url: str = "https://data.binance.vision"
    # Limite oficial: 2400 de peso/minuto por IP. Usamos 80% como teto de segurança.
    binance_weight_limit_per_min: int = 2400
    binance_weight_safety: float = 0.8
    http_concurrency: int = 8

    # --- Universo ---
    min_quote_volume_24h: float = 20_000_000.0  # USDT; filtro de liquidez do scanner
    universe_refresh_minutes: int = 60

    # --- Custos (Binance USDT-M, nível VIP0, sem BNB) ---
    taker_fee: float = 0.0005
    maker_fee: float = 0.0002
    slippage_atr_frac: float = 0.05  # slippage = 5% do ATR por lado (conservador)

    # --- Telegram ---
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    # --- Segurança ---
    # Execução real NÃO existe nesta versão. Esta flag existe apenas para deixar explícito.
    live_trading_enabled: bool = Field(default=False, frozen=True)

    # --- Paper trading ---
    paper_initial_balance: float = 10_000.0
    paper_risk_per_trade: float = 0.005  # 0,5% do saldo por operação


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.lake_dir.mkdir(parents=True, exist_ok=True)
    s.log_dir.mkdir(parents=True, exist_ok=True)
    return s
