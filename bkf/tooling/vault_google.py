from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import subprocess
import sys
import tempfile
import termios
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path

if __name__ == "__main__":
    # ext: a clone of the public repository has no .gitignore, so bytecode written there would make it fail its own clean check.
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_runs
import vault_section
import vault_store
from vault_section import Vault

BKF_URL = "https://github.com/bernardorspachecods/bkf.git"
MAIN_REF = "refs/vault/main"
REVIEWED = (".github/workflows/release.yml", ":(glob)bkf/tooling/vault_*.py", "bkf/tooling/release_runs.py",
            "bkf/tooling/release_signers")
SHA = re.compile(r"[0-9a-f]{40}")
BOUND = re.compile(rf"assertion\.job_workflow_ref == '{re.escape(release_runs.WORKFLOW)}([0-9a-f]{{40}})'")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

POOL = "vault"
REGION = "europe-west1"
ISSUER = "https://token.actions.githubusercontent.com"
ACCESSOR = "roles/secretmanager.secretAccessor"
MANAGER = "roles/secretmanager.secretVersionManager"
VALUES_DELAY = "2592000s"
RECORD_DELAY = "86400s"
SECRET_MANAGER = "secretmanager.googleapis.com"
IAM = "iam.googleapis.com"
STS = "sts.googleapis.com"
LOGGING = "logging.googleapis.com"
MONITORING = "monitoring.googleapis.com"
SERVICES = (SECRET_MANAGER, IAM, STS, "cloudresourcemanager.googleapis.com", LOGGING, MONITORING)
AUDITED = (SECRET_MANAGER, STS, IAM)
LOG_TYPES = ("ADMIN_READ", "DATA_READ", "DATA_WRITE")
LOG_DAYS = 400
CHANNEL = "bkf vault owner"
SUBJECT_LIMIT = 127
STAMP_LENGTH = len("20260101T000000Z")

GCLOUD_SECONDS = 300
PROPAGATING = ("SERVICE_DISABLED", "has not been used in project", "Identity Pool does not exist")
PROPAGATION_TRIES = 18
LOOKS = 30
PAUSE = 10.0
INPUT_LIMIT = 64 * 1024
EXIT_OK = 0
EXIT_DECLINED = 1
EXIT_REFUSED = 2
LATE = ("Google can be late: in the proof, a token given earlier went on reading for 74 s after its grant was removed. "
        "The worst case is the token's own end, under 5 minutes.")

Run = Callable[[list[str], str | None], subprocess.CompletedProcess[str]]


class SetupError(Exception):
    pass


class Google:
    def __init__(self, run: Run, project: str, sleep: Callable[[float], None] = time.sleep) -> None:
        self._run = run
        self.project = project
        self.sleep = sleep

    def do(self, *arguments: str, given: str | None = None) -> str:
        command = ["gcloud", *arguments, f"--project={self.project}", "--format=json", "--quiet"]
        for left in reversed(range(PROPAGATION_TRIES)):
            done = self._run(command, given)
            if done.returncode == 0:
                return done.stdout
            if not left or not any(mark in done.stderr for mark in PROPAGATING):
                break
            self.sleep(PAUSE)
        name = " ".join(argument for argument in arguments if not argument.startswith("--"))
        raise SetupError(f"gcloud {name} failed in the project {self.project}: {done.stderr.strip()[-1000:] or 'no message'}\n"
                         "Fix what it says and run this again: what is already done is not repeated")

    def read(self, *arguments: str) -> object:
        answer = self.do(*arguments)
        try:
            return json.loads(answer)
        except ValueError:
            raise SetupError(f"gcloud {' '.join(arguments)} printed something that is not JSON: check `gcloud version`") from None


def run_gcloud(command: list[str], given: str | None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, input=given or "", capture_output=True, text=True, timeout=GCLOUD_SECONDS, check=False)
    except FileNotFoundError:
        raise SetupError("gcloud is not installed here: run this in Google's Cloud Shell") from None
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"no answer within {GCLOUD_SECONDS} seconds")


@dataclasses.dataclass(frozen=True)
class Grant:
    role: str
    member: str
    conditional: bool = False

    def __str__(self) -> str:
        return f"{self.role} to {self.member}{' under a condition' if self.conditional else ''}"


@dataclasses.dataclass(frozen=True)
class Secret:
    locations: tuple[str, ...]
    delay: str | None
    grants: frozenset[Grant]


@dataclasses.dataclass(frozen=True)
class State:
    number: str
    account: str
    services: frozenset[str]
    policy: Mapping[str, object]
    log_days: int | None
    secrets: Mapping[str, Secret]
    recovery_key: bool
    pool: Mapping[str, object] | None
    providers: Mapping[str, Mapping[str, object]]
    channel: Mapping[str, object] | None
    alerts: Mapping[str, Mapping[str, object]]


@dataclasses.dataclass(frozen=True)
class Wanted:
    vault: Vault
    pin: str
    recovery_key: str | None = None
    address: str | None = None


@dataclasses.dataclass(frozen=True)
class Change:
    what: str
    do: Callable[[Google], object] = dataclasses.field(compare=False, repr=False)
    environment: str | None = None


@dataclasses.dataclass(frozen=True)
class Identity:
    name: str
    release: str
    environment: str


def identities(vault: Vault) -> tuple[Identity, ...]:
    return tuple(Identity(f"{vault.name}-{release}", release, environment.name)
                 for environment in vault.environments.values() for release in (*environment.releases, environment.rotation))


def _pool_path(number: str) -> str:
    return f"projects/{number}/locations/global/workloadIdentityPools/{POOL}"


def member(number: str, identity: str) -> str:
    return f"principalSet://iam.googleapis.com/{_pool_path(number)}/attribute.vault/{identity}"


def subject_prefix(vault: Vault, release: str) -> str:
    return f"{vault.subject}:ref:refs/tags/release/{release}/"


def condition(vault: Vault, release: str, pin: str) -> str:
    return " && ".join((
        f"assertion.repository_id == '{vault.repository_id}'",
        f"assertion.sub.startsWith('{subject_prefix(vault, release)}')",
        f"assertion.job_workflow_ref == '{release_runs.WORKFLOW}{pin}'",
        "assertion.run_attempt == '1'",
        "assertion.runner_environment == 'github-hosted'",
        "assertion.event_name == 'push'",
    ))


def description(name: str, environment: str) -> str:
    return f"bkf vault {name} {environment}"


def secret_delays(vault: Vault) -> dict[str, tuple[str, str | None]]:
    wanted: dict[str, tuple[str, str | None]] = {vault.recovery_secret: (VALUES_DELAY, None)}
    for environment in vault.environments.values():
        for folder in environment.folders:
            wanted[vault.folder_secret(environment.name, folder)] = (VALUES_DELAY, environment.name)
        wanted[vault.record_secret(environment.name)] = (RECORD_DELAY, environment.name)
    return wanted


def grants(vault: Vault) -> dict[tuple[str, Grant], str]:
    wanted: dict[tuple[str, Grant], str] = {}
    for environment in vault.environments.values():
        for release, folders in environment.releases.items():
            reader = member(vault.number, f"{vault.name}-{release}")
            for folder in folders:
                wanted[vault.folder_secret(environment.name, folder), Grant(ACCESSOR, reader)] = environment.name
        rotation = member(vault.number, f"{vault.name}-{environment.rotation}")
        changed = (*(vault.folder_secret(environment.name, folder) for folder in environment.folders),
                   vault.record_secret(environment.name))
        for secret in changed:
            for role in (ACCESSOR, MANAGER):
                wanted[secret, Grant(role, rotation)] = environment.name
        wanted[vault.recovery_secret, Grant(ACCESSOR, rotation)] = environment.name
    return wanted


def alerts(vault: Vault) -> dict[str, tuple[str, str]]:
    releases = "|".join(identity.release for identity in identities(vault))
    declared = (f"principal://iam.googleapis.com/{_pool_path(vault.number)}/subject/{vault.subject}"
                ":ref:refs/tags/release/").replace(".", "[.]")
    secrets = f"/secrets/{vault.name}(-({'|'.join(vault.environments)}))?--"
    refused = "protoPayload.status.code=7"
    return {
        f"bkf vault {vault.name}: a value was read outside its releases": (
            f'protoPayload.serviceName="{SECRET_MANAGER}" AND protoPayload.methodName:"AccessSecretVersion"'
            f' AND protoPayload.resourceName=~"{secrets}" AND NOT {refused}'
            f' AND NOT protoPayload.authenticationInfo.principalSubject=~"^{declared}({releases})/"',
            "Someone who is not a declared release or rotation read a value. If it was not you, run `vault_google.py stop` "
            "for its environment and replace the values."),
        "bkf vaults: access, providers, audit or alerts changed": (
            f'logName:"cloudaudit.googleapis.com%2Factivity" AND NOT {refused}'
            f' AND (protoPayload.methodName:"SetIamPolicy" OR protoPayload.methodName:"DisableService"'
            f' OR protoPayload.serviceName="{IAM}" OR protoPayload.serviceName="{LOGGING}"'
            f' OR (protoPayload.serviceName="{MONITORING}"'
            ' AND protoPayload.methodName=~"AlertPolicy|NotificationChannel|Snooze"))',
            "Expected only when you run `vault_google.py`. If you did not, look at who did in the project's audit logs."),
        "bkf vaults: someone was refused": (
            f'(protoPayload.serviceName="{SECRET_MANAGER}" AND {refused})'
            f' OR (protoPayload.serviceName="{STS}" AND protoPayload.status.code>0)',
            "A secret refused a permission, or an identity was refused. Nothing was read. The audit log says who asked."),
    }


def _last(resource: Mapping[str, object]) -> str:
    return str(resource["name"]).rsplit("/", 1)[-1]


def _grants_of(policy: Mapping[str, object]) -> frozenset[Grant]:
    return frozenset(Grant(binding["role"], who, "condition" in binding)
                     for binding in policy.get("bindings", ()) for who in binding.get("members", ()))


def read_secrets(google: Google, chosen: Callable[[str], bool] = lambda name: True) -> dict[str, Secret]:
    found = {}
    for entry in google.read("secrets", "list"):
        name = _last(entry)
        if chosen(name):
            replicas = entry.get("replication", {}).get("userManaged", {}).get("replicas", ())
            found[name] = Secret(tuple(replica["location"] for replica in replicas), entry.get("versionDestroyTtl"),
                                 _grants_of(google.read("secrets", "get-iam-policy", name) or {}))
    return found


def read_pool(google: Google) -> Mapping[str, object] | None:
    pools = google.read("iam", "workload-identity-pools", "list", "--location=global", "--show-deleted")
    return next((pool for pool in pools if _last(pool) == POOL), None)


def read_providers(google: Google) -> dict[str, Mapping[str, object]]:
    listed = google.read("iam", "workload-identity-pools", "providers", "list", "--location=global",
                         f"--workload-identity-pool={POOL}", "--show-deleted")
    return {_last(provider): provider for provider in listed}


def read_channel(google: Google) -> Mapping[str, object] | None:
    channels = google.read("beta", "monitoring", "channels", "list")
    ours = [channel for channel in channels if channel.get("type") == "email" and channel.get("displayName") == CHANNEL]
    return min(ours, key=lambda channel: channel["name"], default=None)


def read_state(google: Google, vault: Vault) -> State:
    project = google.read("projects", "describe", google.project)
    accounts = google.read("auth", "list", "--filter=status:ACTIVE")
    services = frozenset(service["config"]["name"] for service in google.read("services", "list", "--enabled"))
    secrets = read_secrets(google) if SECRET_MANAGER in services else {}
    versions = (google.read("secrets", "versions", "list", vault.recovery_secret)
                if vault.recovery_secret in secrets else [])
    pool = read_pool(google) if IAM in services else None
    watched = MONITORING in services
    return State(
        number=str(project["projectNumber"]),
        account=accounts[0]["account"] if accounts else "",
        services=services,
        policy=google.read("projects", "get-iam-policy", google.project),
        log_days=google.read("logging", "buckets", "describe", "_Default", "--location=global").get("retentionDays")
        if LOGGING in services else None,
        secrets=secrets,
        recovery_key=any(version.get("state") == "ENABLED" for version in versions),
        pool=pool,
        providers=read_providers(google) if pool is not None and pool.get("state") != "DELETED" else {},
        channel=read_channel(google) if watched else None,
        alerts={alert.get("displayName", ""): alert for alert in google.read("monitoring", "policies", "list")}
        if watched else {},
    )


def bound_commits(vault: Vault, state: State) -> frozenset[str]:
    names = {identity.name for identity in identities(vault)}
    bound = set()
    for name, provider in state.providers.items():
        if name in names or str(provider.get("description", "")).startswith(description(vault.name, "")):
            found = BOUND.search(str(provider.get("attributeCondition", "")))
            if found is None:
                raise SetupError(f"the provider {name} exists in Google and names no bkf commit, so this program did "
                                 "not make it: see who did in the audit logs before you delete it")
            bound.add(found.group(1))
    return frozenset(bound)


def _problems(wanted: Wanted, state: State) -> list[str]:
    vault, found = wanted.vault, []
    if state.number != vault.number:
        found.append(f"the project {vault.project} has the number {state.number} in Google, and the section says "
                     f"{vault.number}: with another number the grants would go to someone else's identities")
    for identity in identities(vault):
        length = len(subject_prefix(vault, identity.release)) + STAMP_LENGTH
        if length > SUBJECT_LIMIT:
            found.append(f"the tags of {identity.release} make a subject of {length} characters and Google accepts "
                         f"{SUBJECT_LIMIT}: give that release environment a shorter name")
        oidc = state.providers.get(identity.name, {}).get("oidc", {})
        if identity.name in state.providers and (oidc.get("jwksJson") or oidc.get("allowedAudiences") or not oidc):
            found.append(f"the provider {identity.name} has its own signing keys, its own audiences or another kind, which this "
                         "program never sets: see who did it in the audit logs, and clear it in Google's console")
    for name in secret_delays(vault):
        if name in state.secrets and state.secrets[name].locations != (REGION,):
            where = ", ".join(state.secrets[name].locations) or "a place Google chooses"
            found.append(f"the secret {name} is kept in {where} and not in {REGION}, which Google cannot change: move its values "
                         "and delete it yourself; this program never deletes a secret")
    if state.pool is not None and state.pool.get("state") == "DELETED":
        found.append(f"the identity pool {POOL} was deleted: bring it back with `gcloud iam workload-identity-pools undelete "
                     f"{POOL} --location=global --project={vault.project}`")
    if wanted.recovery_key is None and not state.recovery_key:
        found.append("Google has no recovery key: run setup with --recovery-key and its public half")
    if wanted.address is None and state.channel is None:
        found.append("Google has no address for the alerts: run setup and give one")
    return found


def _command(*arguments: str, given: str | None = None) -> Callable[[Google], object]:
    return lambda google: google.do(*arguments, given=given)


def _audit_lines(policy: Mapping[str, object]) -> list[str]:
    configs = {config["service"]: config.get("auditLogConfigs", []) for config in policy.get("auditConfigs", ())}
    lines = []
    for service in AUDITED:
        logged = configs.get(service, [])
        exempted = sorted({who for entry in logged for who in entry.get("exemptedMembers", ())})
        if set(LOG_TYPES) - {entry.get("logType") for entry in logged}:
            lines.append(f"log every read and write of {service} (Data Access)")
        if exempted:
            lines.append(f"log {service} also for {', '.join(exempted)}, now left out of its logs")
    return lines


def _with_audit(policy: Mapping[str, object]) -> dict[str, object]:
    others = [config for config in policy.get("auditConfigs", ()) if config["service"] not in AUDITED]
    ours = [{"service": service, "auditLogConfigs": [{"logType": kind} for kind in LOG_TYPES]} for service in AUDITED]
    return {**policy, "auditConfigs": [*others, *ours]}


def _write_audit(google: Google) -> None:
    policy = google.read("projects", "get-iam-policy", google.project)
    if not policy.get("etag"):
        raise SetupError("Google gave the project's policy without an etag, so writing it could undo someone else's change: "
                         "run this again")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "policy.json"
        path.write_text(json.dumps(_with_audit(policy)), encoding="utf-8")
        google.do("projects", "set-iam-policy", google.project, str(path))


def _pool_changes(state: State) -> list[Change]:
    if state.pool is None:
        return [Change(f"create the identity pool {POOL}",
                       _command("iam", "workload-identity-pools", "create", POOL, "--location=global"))]
    if state.pool.get("disabled"):
        return [Change(f"turn on the identity pool {POOL}, which is disabled",
                       _command("iam", "workload-identity-pools", "update", POOL, "--location=global", "--no-disabled"))]
    return []


def _provider(verb: str, name: str, *flags: str) -> Callable[[Google], object]:
    return _command("iam", "workload-identity-pools", "providers", verb, name, "--location=global",
                    f"--workload-identity-pool={POOL}", *flags)


def _provider_changes(wanted: Wanted, state: State) -> list[Change]:
    vault, changes = wanted.vault, []
    for identity in identities(vault):
        name, environment = identity.name, identity.environment
        rule = condition(vault, identity.release, wanted.pin)
        mapping = {"google.subject": "assertion.sub", "attribute.vault": f"'{name}'"}
        label = description(vault.name, environment)
        settings = (f"--issuer-uri={ISSUER}", f"--attribute-condition={rule}", f"--description={label}",
                    f"--attribute-mapping={','.join(f'{key}={value}' for key, value in mapping.items())}")
        found = state.providers.get(name)
        if found is None:
            changes.append(Change(f"create the provider {name}, which accepts a token only when\n      {rule}",
                                  _provider("create-oidc", name, *settings), environment))
            continue
        if found.get("state") == "DELETED":
            changes.append(Change(f"bring back the provider {name}, which was deleted", _provider("undelete", name), environment))
        fields = (("condition", found.get("attributeCondition"), rule), ("mapping", found.get("attributeMapping"), mapping),
                  ("issuer", found.get("oidc", {}).get("issuerUri"), ISSUER), ("description", found.get("description"), label))
        differs = [f"\n      {field} now:  {now}\n      {field} then: {then}" for field, now, then in fields if now != then]
        if differs:
            changes.append(Change(f"change the provider {name}{''.join(differs)}", _provider("update-oidc", name, *settings),
                                  environment))
        if found.get("disabled"):
            changes.append(Change(f"turn on the provider {name}, which is disabled (this undoes a stop)",
                                  _provider("update-oidc", name, "--no-disabled"), environment))
    return changes


def _secret_changes(wanted: Wanted, state: State) -> list[Change]:
    changes = []
    for name, (delay, environment) in secret_delays(wanted.vault).items():
        days = "1 day" if delay == RECORD_DELAY else "30 days"
        if name not in state.secrets:
            changes.append(Change(
                f"create the secret {name} in {REGION}, older versions destroyed after {days}",
                _command("secrets", "create", name, "--replication-policy=user-managed", f"--locations={REGION}",
                         f"--version-destroy-ttl={delay}"), environment))
        elif state.secrets[name].delay != delay:
            changes.append(Change(
                f"destroy older versions of {name} after {days} (now: {state.secrets[name].delay or 'at once'})",
                _command("secrets", "update", name, f"--version-destroy-ttl={delay}"), environment))
    if not state.recovery_key:
        secret, key = wanted.vault.recovery_secret, wanted.recovery_key
        changes.append(Change(f"put the recovery key {vault_store.fingerprint(key.encode())} in {secret}",
                              _command("secrets", "versions", "add", secret, "--data-file=-", given=key)))
    return changes


def _grant_changes(wanted: Wanted, state: State) -> list[Change]:
    return [Change(f"grant {grant} on {secret}",
                   _command("secrets", "add-iam-policy-binding", secret, f"--member={grant.member}", f"--role={grant.role}",
                            "--condition=None"), environment)
            for (secret, grant), environment in grants(wanted.vault).items()
            if secret not in state.secrets or grant not in state.secrets[secret].grants]


def _alert_body(name: str, rule: str, text: str, channels: Iterable[str]) -> dict[str, object]:
    return {
        "displayName": name, "enabled": True, "combiner": "OR",
        "documentation": {"content": text, "mimeType": "text/markdown"},
        "conditions": [{"displayName": name, "conditionMatchedLog": {"filter": rule}}],
        "alertStrategy": {"notificationRateLimit": {"period": "300s"}, "autoClose": "1800s"},
        "notificationChannels": sorted(channels),
    }


def _alert_difference(body: Mapping[str, object], found: Mapping[str, object], channel: str | None) -> list[str]:
    conditions = found.get("conditions", [])
    rules = [entry.get("conditionMatchedLog", {}).get("filter") for entry in conditions]
    strategy = found.get("alertStrategy", {})
    differs = {
        "it is turned off": found.get("enabled", True) is not True,
        "it watches for something else": rules != [entry["conditionMatchedLog"]["filter"] for entry in body["conditions"]],
        "it does not write to the owner": channel is None or channel not in found.get("notificationChannels", ()),
        "it writes at another rate": strategy.get("notificationRateLimit") != body["alertStrategy"]["notificationRateLimit"]
        or strategy.get("autoClose") != body["alertStrategy"]["autoClose"],
        "its text is another": found.get("documentation", {}).get("content") != body["documentation"]["content"],
    }
    return [reason for reason, holds in differs.items() if holds]


def _write_alert(name: str, rule: str, text: str, found: Mapping[str, object] | None) -> Callable[[Google], object]:
    def write(google: Google) -> None:
        channel = read_channel(google)
        if channel is None:
            raise SetupError("Google does not list the address of the alerts yet: run this again in a minute")
        body = _alert_body(name, rule, text, {channel["name"], *(found or {}).get("notificationChannels", ())})
        if found is None:
            google.do("monitoring", "policies", "create", f"--policy={json.dumps(body)}")
        else:
            google.do("monitoring", "policies", "update", str(found["name"]),
                      f"--policy={json.dumps({**body, 'name': found['name']})}")
    return write


def _alert_changes(wanted: Wanted, state: State) -> list[Change]:
    changes = []
    channel = state.channel
    if channel is None:
        changes.append(Change(f"send the alerts to {wanted.address}",
                              _command("beta", "monitoring", "channels", "create", "--type=email", f"--display-name={CHANNEL}",
                                       f"--channel-labels=email_address={wanted.address}")))
    elif channel.get("enabled", True) is not True:
        changes.append(Change(f"turn on the alerts' address {_address(channel)}, which is off",
                              _command("beta", "monitoring", "channels", "update", str(channel["name"]), "--enabled")))
    for name, (rule, text) in alerts(wanted.vault).items():
        found = state.alerts.get(name)
        if found is None:
            changes.append(Change(f"create the alert \"{name}\", for\n      {rule}", _write_alert(name, rule, text, None)))
        elif reasons := _alert_difference(_alert_body(name, rule, text, ()), found, channel["name"] if channel else None):
            changes.append(Change(f"put back the alert \"{name}\" ({'; '.join(reasons)}), for\n      {rule}",
                                  _write_alert(name, rule, text, found)))
    return changes


def _address(channel: Mapping[str, object]) -> str:
    return str(channel.get("labels", {}).get("email_address", "an unknown address"))


def plan(wanted: Wanted, state: State) -> list[Change]:
    if problems := _problems(wanted, state):
        raise SetupError("\n".join(problems))
    changes = []
    if missing := [service for service in SERVICES if service not in state.services]:
        changes.append(Change(f"turn on the services {', '.join(missing)}", _command("services", "enable", *missing)))
    if audit := _audit_lines(state.policy):
        changes.append(Change("; ".join(audit), _write_audit))
    if (state.log_days or 0) < LOG_DAYS:
        changes.append(Change(f"keep the logs {LOG_DAYS} days (now: {state.log_days or 'unknown'})",
                              _command("logging", "buckets", "update", "_Default", "--location=global",
                                       f"--retention-days={LOG_DAYS}")))
    return [*changes, *_pool_changes(state), *_secret_changes(wanted, state), *_provider_changes(wanted, state),
            *_grant_changes(wanted, state), *_alert_changes(wanted, state)]


def _is_google_agent(role: str, who: str) -> bool:
    return (role.lower().endswith("serviceagent")
            and re.fullmatch(r"serviceAccount:service-[0-9]+@[a-z0-9.-]+\.iam\.gserviceaccount\.com", who) is not None)


def strangers(vault: Vault, state: State) -> list[str]:
    known = {identity.name for identity in identities(vault)}
    found = [f"provider {name} ({provider.get('description') or 'no description'})"
             for name, provider in state.providers.items() if name not in known and provider.get("state") != "DELETED"]
    secrets, wanted = secret_delays(vault), grants(vault)
    for name, secret in state.secrets.items():
        extra = sorted(str(grant) for grant in secret.grants if (name, grant) not in wanted)
        if name not in secrets:
            found.append(f"secret {name}, " + (f"with {'; '.join(extra)}" if extra else "with no grant"))
        else:
            found += [f"on the secret {name}: {grant}" for grant in extra]
    for grant in sorted(_grants_of(state.policy), key=str):
        if not _is_google_agent(grant.role, grant.member) and grant != Grant("roles/owner", f"user:{state.account}"):
            found.append(f"on the whole project: {grant}")
    for config in state.policy.get("auditConfigs", ()):
        exempted = sorted({who for entry in config.get("auditLogConfigs", ()) for who in entry.get("exemptedMembers", ())})
        if config["service"] == "allServices" and exempted:
            found.append(f"left out of the logs of every service: {', '.join(exempted)}")
    return found


def apply(changes: Iterable[Change], google: Google, say: Callable[[str], None] = lambda text: None) -> None:
    for change in changes:
        say(f"  {change.what.splitlines()[0]}")
        change.do(google)


def stopping(name: str, environment: str, providers: Mapping[str, Mapping[str, object]],
             secrets: Mapping[str, Secret]) -> list[Change]:
    ours = _of_environment(name, environment, providers)
    changes = [Change(f"disable the provider {identity}",
                      _provider("update-oidc", identity, "--disabled"), environment)
               for identity, provider in ours.items() if not provider.get("disabled")]
    for secret, found in secrets.items():
        for role, who in sorted({(grant.role, grant.member) for grant in found.grants if _identity(grant) in ours}):
            changes.append(Change(f"remove {role} to {who} on {secret}",
                                  _command("secrets", "remove-iam-policy-binding", secret, f"--member={who}", f"--role={role}",
                                           "--all"), environment))
    return changes


def _identity(grant: Grant) -> str | None:
    marker = f"/workloadIdentityPools/{POOL}/attribute.vault/"
    return grant.member.partition(marker)[2] if marker in grant.member else None


def _of_environment(name: str, environment: str,
                    providers: Mapping[str, Mapping[str, object]]) -> dict[str, Mapping[str, object]]:
    label = description(name, environment)
    return {identity: provider for identity, provider in providers.items()
            if provider.get("description") == label and provider.get("state") != "DELETED"}


class Clone:
    def __init__(self, root: Path, source: str = BKF_URL) -> None:
        self.root = root
        self.source = source

    def _git(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(self.root), "-c", "core.fsmonitor=false", *arguments],
                              capture_output=True, text=True, errors="replace", check=False)

    def _output(self, *arguments: str) -> str:
        done = self._git(*arguments)
        if done.returncode:
            raise SetupError(f"git {arguments[0]} failed in {self.root}: {done.stderr.strip()[-500:]}\n"
                             f"Run this from a clone of {self.source}")
        return done.stdout.strip()

    def _descends(self, commit: str, ancestor: str) -> bool:
        return self._git("merge-base", "--is-ancestor", ancestor, commit).returncode == 0

    def running(self) -> str:
        if changed := self._output("status", "--porcelain", "--untracked-files=all", "--", "bkf/tooling", ".github/workflows"):
            raise SetupError(f"this clone is not what its commit says:\n{changed}\nPut it back, then run this again")
        return self._output("rev-parse", "HEAD")

    def checkout(self, commit: str) -> str:
        return f"git -C {self.root} checkout {commit}"

    def approve(self, bound: Collection[str], pin: str) -> str:
        running = self.running()
        if bound and running not in bound:
            raise SetupError(f"this clone is at {running} and Google is bound to {', '.join(sorted(bound))}: only the bound commit "
                             f"may change Google. Run `{self.checkout(min(bound))}`, then this again")
        self._output("fetch", "--quiet", "--no-tags", self.source, f"+refs/heads/main:{MAIN_REF}")
        if not self._descends(MAIN_REF, pin):
            raise SetupError(f"the pin {pin} is not on main of {self.source}: pin a commit of main in the repository's workflows")
        for commit in sorted(bound) or [running]:
            if not self._descends(pin, commit):
                raise SetupError(f"the pin {pin} is older than {commit}, which {'Google is bound to' if bound else 'runs here'}: "
                                 "an older bkf may skip checks, so pin that commit or a later one")
        return self._output("diff", "--no-ext-diff", "--no-textconv", "--no-color", running, pin, "--", *REVIEWED)


class Terminal:
    def interactive(self) -> bool:
        return sys.stdin.isatty()

    def say(self, text: str) -> None:
        print("".join(char if char.isprintable() or char in "\n\t" else "?" for char in text), flush=True)

    def ask(self, prompt: str) -> str:
        print(prompt, end=" ", flush=True)
        return sys.stdin.readline().strip()

    def paste(self, prompt: str, complete: Callable[[str], bool]) -> str:
        self.say(prompt)
        terminal = sys.stdin.fileno()
        before = termios.tcgetattr(terminal)
        unlimited = termios.tcgetattr(terminal)
        unlimited[3] &= ~termios.ICANON
        unlimited[6][termios.VMIN], unlimited[6][termios.VTIME] = 1, 0
        termios.tcsetattr(terminal, termios.TCSADRAIN, unlimited)
        pasted = b""
        try:
            while not (pasted.endswith(b"\n") and complete(pasted.decode("utf-8", "replace"))):
                more = os.read(terminal, 4096)
                pasted += more
                if not more or b"\x04" in more or len(pasted) > INPUT_LIMIT:
                    raise SetupError("nothing usable was pasted: run this again")
        finally:
            termios.tcsetattr(terminal, termios.TCSAFLUSH, before)
        return pasted.decode("utf-8", "replace").strip()


def _is_whole_json(text: str) -> bool:
    try:
        json.loads(text)
    except ValueError:
        return bool(text.strip()) and text.endswith("\n\n")
    return True


def read_input(path: Path, what_to_do: str) -> str:
    try:
        with path.open("rb") as opened:
            content = opened.read(INPUT_LIMIT + 1)
    except OSError as error:
        raise SetupError(f"{path} cannot be read ({error.strerror}): {what_to_do}") from None
    if len(content) > INPUT_LIMIT:
        raise SetupError(f"{path} is over {INPUT_LIMIT // 1024} KiB: {what_to_do}")
    return content.decode("utf-8", "replace").strip()


def parse_given(text: str, source: str) -> tuple[Vault, str, dict]:
    try:
        given = json.loads(text)
    except ValueError as error:
        raise SetupError(f"{source} is not JSON ({error}): give all that `bkf vault setup` printed, and nothing else") from None
    if not isinstance(given, dict) or set(given) != {"pin", "vault"}:
        raise SetupError(f"{source} is not the pin and the vault section alone: give what `bkf vault setup` printed")
    if not isinstance(given["pin"], str) or not SHA.fullmatch(given["pin"]):
        raise SetupError("the pin is not a commit of 40 lowercase hex characters")
    try:
        return vault_section.parse_section(given["vault"]), given["pin"], given
    except vault_section.SectionError as error:
        raise SetupError(str(error)) from None


def _lines(value: object, path: str = "") -> list[str]:
    if isinstance(value, dict):
        return [line for key, inner in value.items() for line in _lines(inner, f"{path}.{key}" if path else key)]
    text = ", ".join(value) if isinstance(value, list) else str(value)
    if vault_section.AGE_RECIPIENT.fullmatch(text):
        text = _key_line(text)
    return [f"  {path}: {text}"]


def _key_line(key: str) -> str:
    return f"{key[:16]}...{key[-8:]} (fingerprint {vault_store.fingerprint(key.encode())})"


def _public_half(key: str, source: str) -> str:
    if "AGE-SECRET-KEY" in key.upper():
        raise SetupError(f"{source} holds the PRIVATE half of a recovery key, which only your paper may hold. Do not use that "
                         "key: delete every copy, make a new one and give its public half alone")
    if not vault_section.AGE_RECIPIENT.fullmatch(key):
        raise SetupError(f"{source} is not the public half of an age key: it is one line that starts with age1, which "
                         "`age-keygen -y` prints")
    return key


def _paste_recovery_key(terminal: Terminal) -> str:
    key = terminal.paste("Paste the public half of the recovery key (age1...), then Enter:", lambda text: bool(text.strip()))
    return _public_half(key, "what was pasted")


def _confirm_recovery_key(terminal: Terminal, key: str) -> str:
    terminal.say(f"The fingerprint of the recovery key is {vault_store.fingerprint(key.encode())}. It must be the one you "
                 "noted where the key was made (the start of the SHA-256 of its public half, without the line break).")
    if terminal.ask("Type y if it is:") != "y":
        raise SetupError("the recovery key was not confirmed, so nothing was changed")
    return key


def _ask_address(terminal: Terminal) -> str:
    address = terminal.ask("Email address for the alerts:")
    if not EMAIL.fullmatch(address):
        raise SetupError(f"{address!r} is not an email address: run this again")
    return address


def _until_none(look: Callable[[], list[Change]], google: Google) -> None:
    for left in reversed(range(LOOKS)):
        changes = look()
        if not changes:
            return
        if left:
            google.sleep(PAUSE)
    raise SetupError("Google does not show yet:\n" + "\n".join(f"  {change.what}" for change in changes)
                     + "\nRun this again: it goes on from what Google shows")


@dataclasses.dataclass(frozen=True)
class Program:
    terminal: Terminal
    clone: Clone
    run: Run = run_gcloud
    sleep: Callable[[float], None] = time.sleep

    def _google(self, project: str) -> Google:
        return Google(self.run, project, self.sleep)

    def _agreed(self) -> bool:
        if self.terminal.ask("Type y to change Google, anything else cancels:") == "y":
            return True
        self.terminal.say("Cancelled: nothing was changed.")
        return False

    def _show(self, title: str, lines: Iterable[str]) -> None:
        self.terminal.say("\n".join([f"\n{title}", *lines]))

    def _given(self, file: Path | None) -> tuple[Vault, str, dict]:
        if file is None:
            pasted = self.terminal.paste("Paste what `bkf vault setup` printed on the Mac:", _is_whole_json)
            return parse_given(pasted, "what was pasted")
        again = "upload the file that holds all that `bkf vault setup` printed on the Mac, and name it after --given"
        return parse_given(read_input(file, again), str(file))

    def setup(self, dry_run: bool, given_file: Path | None, key_file: Path | None) -> int:
        vault, pin, given = self._given(given_file)
        key = None
        if key_file is not None:
            again = "name after --recovery-key the file that holds the public half alone"
            key = _public_half(read_input(key_file, again), str(key_file))
        return self._bring(vault, pin, given, dry_run, None, key)

    def start(self, name: str, environment: str, given_file: Path | None) -> int:
        vault, pin, given = self._given(given_file)
        if vault.name != name or environment not in vault.environments:
            raise SetupError(f"what was given is the vault {vault.name} with {', '.join(vault.environments)}, "
                             f"not {name} {environment}")
        return self._bring(vault, pin, given, False, environment, None)

    def _bring(self, vault: Vault, pin: str, given: dict, dry_run: bool, only: str | None, key: str | None) -> int:
        google, terminal = self._google(vault.project), self.terminal
        self._show("What the Mac gave:", _lines(given))
        state = read_state(google, vault)
        bound = bound_commits(vault, state)
        if only is not None and bound != {pin}:
            raise SetupError(f"start keeps the bkf commit, and Google is bound to {', '.join(sorted(bound)) or 'none'}, not to "
                             f"the pin {pin}: run setup, which moves it and starts the environment too")
        difference = self.clone.approve(bound, pin)
        self._show(f"bkf from {'the bound commit' if bound else 'the commit running here'} to the pin:",
                   [difference or "  nothing differs in release.yml and the vault's code"])
        wanted = Wanted(vault, pin, *(() if only else self._inputs(state, key)))
        changes = plan(wanted, state)
        if found := strangers(vault, state):
            self._show("Not known to this vault, and left as it is:", [f"  {line}" for line in found])
        if state.channel is not None:
            self._show("Alerts go to:", [f"  {_address(state.channel)}"])
        chosen = [change for change in changes if only is None or change.environment == only]
        self._show("Changes in Google:", [f"  {change.what}" for change in chosen] or ["  none"])
        if len(chosen) != len(changes):
            terminal.say(f"\nsetup would also make {len(changes) - len(chosen)} other changes; run it to see them.")
        if not chosen or dry_run:
            return EXIT_OK
        if not self._agreed():
            return EXIT_DECLINED
        apply(chosen, google, terminal.say)
        _until_none(lambda: [change for change in plan(wanted, read_state(google, vault))
                             if only is None or change.environment == only], google)
        terminal.say("\nGoogle shows all of it. An alert that access changed is expected now.")
        if only is not None:
            terminal.say(f"{only} is started. {LATE}")
        if pin != self.clone.running():
            terminal.say(f"Google is now bound to {pin}. Move this clone to it: {self.clone.checkout(pin)}")
        return EXIT_OK

    def _inputs(self, state: State, key: str | None) -> tuple[str | None, str | None]:
        recovery = None
        if not state.recovery_key:
            recovery = _confirm_recovery_key(self.terminal, key or _paste_recovery_key(self.terminal))
        elif key is not None:
            self.terminal.say("\nGoogle already has a recovery key, and it stays: the one given now is not used.")
        return recovery, None if state.channel is not None else _ask_address(self.terminal)

    def stop(self, name: str, environment: str, project: str | None) -> int:
        terminal = self.terminal
        project = project or terminal.ask("Google project of the vault:")
        if not vault_section.PROJECT.fullmatch(project):
            raise SetupError(f"{project!r} is not a Google project id")
        google = self._google(project)
        prefix, recovery = f"{name}-{environment}--", f"{name}--recovery"

        def secrets() -> dict[str, Secret]:
            return read_secrets(google, lambda secret: secret.startswith(prefix) or secret == recovery)

        providers, found = read_providers(google), secrets()
        ours = _of_environment(name, environment, providers)
        if not ours:
            raise SetupError(f"no provider in {project} belongs to {name} {environment}: check the three names")
        changes = stopping(name, environment, providers, found)
        others = [f"  on the secret {secret}: {grant}" for secret, entry in found.items() if secret != recovery
                  for grant in sorted(entry.grants, key=str) if _identity(grant) not in ours]
        if others:
            self._show("Not known to this vault, and STILL OPEN after a stop; remove it in Google's console:", others)
        self._show(f"To stop {name} {environment}:", [f"  {change.what}" for change in changes] or ["  nothing: it is stopped"])
        if not changes:
            return EXIT_OK
        if not self._agreed():
            return EXIT_DECLINED
        failures = []
        for change in changes:
            try:
                apply([change], google, terminal.say)
            except SetupError as error:
                failures.append(str(error))
                terminal.say(f"  FAILED: {error}")
        try:
            _until_none(lambda: stopping(name, environment, read_providers(google), secrets()), google)
        except SetupError as error:
            raise SetupError("\n".join([f"{name} {environment} is NOT stopped.", *failures, str(error)])) from None
        terminal.say(f"\nGoogle shows the providers disabled and the grants gone. {LATE}")
        return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vault_google.py",
        description="Bring Google to what a repository's vault section asks for. Run it as the project's owner in Google's "
                    "Cloud Shell, from a clone of bkf that stays there. It shows every change and asks before making it.")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="give what `bkf vault setup` printed on the Mac, see the changes and make them")
    setup.add_argument("--dry-run", action="store_true", help="only show the changes")
    setup.add_argument("--recovery-key", type=Path, metavar="FILE",
                       help="the public half of the recovery key, the first time; pasted when left out")
    stop = commands.add_parser("stop", help="the kill switch: disable an environment's providers and remove its grants")
    start = commands.add_parser("start", help="undo a stop: put back what setup wants for that environment")
    for command in (stop, start):
        command.add_argument("name", help="the vault's name")
        command.add_argument("environment", help="the vault environment, such as production")
    for command in (setup, start):
        command.add_argument("--given", type=Path, metavar="FILE",
                             help="what `bkf vault setup` printed; pasted when left out")
    stop.add_argument("--project", help="the vault's Google project id; asked for when left out")
    return parser


def main(argv: list[str] | None = None, program: Program | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    program = program or Program(Terminal(), Clone(Path(__file__).resolve().parents[2]))
    try:
        if not program.terminal.interactive():
            raise SetupError("a person approves each change to Google at a terminal: run this in yours")
        if arguments.command == "setup":
            return program.setup(arguments.dry_run, arguments.given, arguments.recovery_key)
        if arguments.command == "stop":
            return program.stop(arguments.name, arguments.environment, arguments.project)
        return program.start(arguments.name, arguments.environment, arguments.given)
    except SetupError as error:
        print(f"vault_google.py: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except KeyboardInterrupt:
        print("\nvault_google.py: interrupted; run it again to see what Google still lacks", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
