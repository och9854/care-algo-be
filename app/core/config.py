from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str
    CORS_ORIGINS: list[str] = ["http://localhost:3000"]
    CORS_ALLOW_ORIGIN_REGEX: str = r"https://.*\.vercel\.app"

    # Clerk JWT verification
    CLERK_JWKS_URL: str = ""

    # YouTube Data API + Google OAuth
    YOUTUBE_API_KEY: str = ""
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/auth/youtube/callback"
    FRONTEND_URL: str = "http://localhost:3000"

    class Config:
        env_file = ".env"


settings = Settings()
