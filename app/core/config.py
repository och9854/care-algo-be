from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str
    CORS_ORIGINS: list[str] = ["http://localhost:3000"]

    # Clerk JWT verification
    CLERK_JWKS_URL: str = ""

    # YouTube Data API
    YOUTUBE_API_KEY: str = ""

    class Config:
        env_file = ".env"


settings = Settings()
