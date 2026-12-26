from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Service:
    name: str
    stores: tuple[str, ...]
    tokens: tuple[str, ...] = ()
    not_audited: str | None = None


CLOUDFLARE = Service(
    "Cloudflare",
    (
        ".wrangler/config/",
        "Library/Preferences/.wrangler/config/",
        ".config/.wrangler/config/",
        "Library/Preferences/cloudflare/config/",
        ".config/cloudflare/config/",
    ),
    ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_API_KEY", "CF_API_TOKEN", "CF_API_KEY"),
)

GCLOUD = Service(
    "gcloud",
    (".config/gcloud/application_default_credentials.json",),
    ("CLOUDSDK_AUTH_ACCESS_TOKEN", "GOOGLE_OAUTH_ACCESS_TOKEN"),
)

SERVICES = (
    Service("Supabase", (".supabase/",), ("SUPABASE_ACCESS_TOKEN",)),
    Service("Vercel", (".vercel/auth.json", "Library/Application Support/com.vercel.cli/", ".local/share/com.vercel.cli/"),
            ("VERCEL_TOKEN",)),
    Service("Railway", (".railway/",), ("RAILWAY_TOKEN", "RAILWAY_API_TOKEN")),
    Service("Infisical", (".infisical/",), ("INFISICAL_TOKEN",)),
    CLOUDFLARE,
    GCLOUD,
    Service("AWS", (".aws/credentials",), not_audited="No check for it has been asked for yet."),
    Service("netrc", (".netrc",), not_audited="It holds logins of any host, so its presence says nothing about Production."),
    Service("git", (".git-credentials",), not_audited="It is the login git pushes with, which agents need open."),
    Service("PyPI", (".pypirc",), not_audited="It publishes packages and does not reach Production."),
    Service("npm", (".npmrc",), not_audited="It is also npm's settings file, so its presence is not a login."),
    Service("GitHub", (".config/gh/hosts.yml",), not_audited="Agents need this login open to work."),
    Service("Codex", (".codex/auth.json",), not_audited="The agent itself runs on this login."),
    Service("Gemini", (".gemini/oauth_creds.json",), not_audited="The agent itself runs on this login."),
    Service("Claude", (".claude/.credentials.json",), not_audited="The agent itself runs on this login."),
    Service("sops", (".config/sops/age/",), not_audited="It is a decryption key, not a login that can be closed."),
    Service("SSH", (".ssh/",), not_audited="Its keys stay on the Mac by design and there is no session to close."),
)
AUDITED = tuple(service for service in SERVICES if service.not_audited is None)
