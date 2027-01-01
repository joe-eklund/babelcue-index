"""Settings, read from environment variables (see .env.example)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    database_url: str = "postgresql://index:index@localhost:5432/index"
    # The address people use. Passkeys only work for exactly this one.
    site_url: str = "http://localhost:8090"
    # How visitors reach whoever runs the site: an email address, or a link to a page.
    contact: str = Field("contact@example.com", pattern=r"^([^\s@:/]+@[^\s@:/]+|https://[^\s/]+(/\S*)?)$")
    # The code that this site runs. Whoever changes it links to their own version.
    source_link: str = Field("https://github.com/joe-eklund/babelcue-index", pattern=r"^https://[^\s/]+(/\S*)?$")
    # Whether the admin page shows when deploy/backup.sh last worked.
    show_backups: bool = True
    # Off unless the server turns it on, so that copies for testing are not found.
    allow_search_engines: bool = False
    sheet_id: str = "1nAMVVnmk3vSaUiuFXcN7D0R69FHIP4tfIkTdThTkXEk"

    # Looks up IMDb and TMDB numbers at Wikidata, which likes to know who is asking.
    find_numbers: bool = False
    wikidata_user_agent: str = "title-matcher/1.0"

    # Requests per IP address.
    pages_per_minute: int = Field(120, ge=1)
    api_per_hour: int = Field(30, ge=1)  # downloads of the whole list
    lookups_per_minute: int = Field(60, ge=1)
    sign_in_per_hour: int = Field(30, ge=1)
    session_days: int = Field(14, ge=1)

    # From how many reports, and at what agreement, a verdict holds.
    probably_from: int = Field(2, ge=2)
    probably_share: float = Field(0.75, gt=0.5, le=1)
    settled_from: int = Field(5, ge=2)
    settled_share: float = Field(0.8, gt=0.5, le=1)

    @property
    def sqlalchemy_url(self) -> str:
        url = make_url(self.database_url)
        if url.drivername in ("postgres", "postgresql"):
            url = url.set(drivername="postgresql+psycopg")
        return url.render_as_string(hide_password=False)

    @property
    def origin(self) -> str:
        return self.site_url.rstrip("/")

    @property
    def host(self) -> str:
        return self.origin.split("://", 1)[1].split(":")[0]

    @property
    def is_community(self) -> bool:
        """The one for everybody, and not one that somebody runs for themselves."""
        return self.host == "index.babelcue.com"

    @property
    def contact_is_link(self) -> bool:
        return self.contact.startswith("https://")

    @property
    def secure(self) -> bool:
        return self.origin.startswith("https://")

    @property
    def sheet_link(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
