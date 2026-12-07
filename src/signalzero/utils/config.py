import logging
import secrets
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("SignalZero.Config")

class Settings(BaseSettings):
    # App Settings
    ENV: str = "development"
    HOST: str = "127.0.0.1"
    PORT: int = 8088

    # Database Settings - PostgreSQL/Supabase
    # In development, fallback to sqlite:///signalzero.db for simplicity if Postgres URL is not provided
    DATABASE_URL: str = "sqlite:///signalzero.db"

    # Neo4j Settings - AuraDB or local
    NEO4J_URI: str = "bolt://localhost:7687"
    NEO4J_USERNAME: str = "neo4j"
    NEO4J_PASSWORD: str = "neo4j_password"

    # Redis Settings - Upstash or local
    # In development, default to local Redis. If not available, we can mock in memory.
    REDIS_URL: str = "redis://localhost:6379"

    # LLM Settings: tried in this order, providers without a key are skipped
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    NVIDIA_API_KEY: str = ""
    NVIDIA_MODEL: str = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"

    # Webhook Settings
    SLACK_WEBHOOK_URL: str = ""
    DISCORD_WEBHOOK_URL: str = ""

    # Security: key that API clients send as X-API-Key. Empty = API locked (except health)
    SIGNALZERO_API_KEY: str = ""

    # Security: JWT Secret
    JWT_SECRET_KEY: str = ""

    # ArXiv Ingestion Query Settings
    ARXIV_QUERY: str = (
        "cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR "
        "cat:cs.NE OR cat:cs.MA OR cat:cs.RO OR cat:cs.CR OR cat:cs.CY"
    )

    # Detector Threshold Settings
    CROSS_FIELD_MIN_FIELDS: int = 3
    VOCAB_DRIFT_MIN_COUNT: int = 2
    CONVERGENT_MIN_CLUSTER_SIZE: int = 3
    CONVERGENT_LOOKBACK_DAYS: int = 90
    CONVERGENT_SIMILARITY_THRESHOLD: float = 0.78

    # Cross-field detector v2: citation inflation robustness settings
    CROSS_FIELD_INFLUENTIAL_WEIGHT: float = 3.0     # Weight multiplier for influential citations vs non-influential
    CROSS_FIELD_METHODOLOGY_WEIGHT: float = 3.0     # Weight for methodology-intent citations
    CROSS_FIELD_BACKGROUND_WEIGHT: float = 0.5      # Weight for background-intent citations
    CROSS_FIELD_ZSCORE_THRESHOLD: float = 2.0       # Minimum Z-score vs. peers to flag as genuine anomaly
    CROSS_FIELD_BASELINE_WINDOW_DAYS: int = 90      # Rolling window for adaptive baseline computation

    # Agent Settings
    MAX_AGENT_ANALYSIS_PER_RUN: int = 5

    # Data Retention Settings
    DATA_RETENTION_DAYS: int = 365

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

# Load settings
try:
    settings = Settings()
except Exception as e:
    logger.warning(f"Error loading settings from environment/dotenv: {e}. Using defaults.")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

# Resolve and validate JWT Secret according to secure coding guidelines:
# Resolution path: Env Var -> Local File Query -> Ephemeral Random Generation
if not settings.JWT_SECRET_KEY:
    jwt_secret_file = Path("jwt_secret.txt")
    if jwt_secret_file.exists():
        try:
            settings.JWT_SECRET_KEY = jwt_secret_file.read_text(encoding="utf-8").strip()
            logger.info("Loaded JWT secret from jwt_secret.txt")
        except Exception as e:
            logger.error(f"Failed to read jwt_secret.txt: {e}")

    if not settings.JWT_SECRET_KEY:
        settings.JWT_SECRET_KEY = secrets.token_hex(32)
        try:
            jwt_secret_file.write_text(settings.JWT_SECRET_KEY, encoding="utf-8")
            logger.info("Generated and saved new JWT secret to jwt_secret.txt")
        except Exception as e:
            logger.warning(f"Failed to save generated JWT secret to disk: {e}. Using ephemeral key.")

# Detect if we should run in Mock mode for external databases if they aren't reachable
MOCK_DB_MODE = False
if settings.DATABASE_URL == "sqlite:///signalzero.db":
    MOCK_DB_MODE = True
    logger.info("DATABASE_URL is using SQLite default. Running in local SQLite mode.")
