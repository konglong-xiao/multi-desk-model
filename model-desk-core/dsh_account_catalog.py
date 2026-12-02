"""Read DSH account directories and retain a workbench model preference."""
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import threading
import time

import endpoint_readiness
import model_registry as registry
import runtime_paths
import yaml

STATE = Path(__file__).resolve().parent / "agent-runtime/state"
NATIVE = "dsh-acp-models.json"
SELECTION = "dsh-account-selection.json"
QUOTA_FALLBACK = "dsh-quota-fallback.json"
PROVIDER = "dsh-desktop"


def configured_home():
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")


def read_json(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return fallback


def model_row(model, provider, account=""):
    code, name = model["id"], model["name"]
    billing = model.get("billing") or {}
    credits = billing.get("credits", "")
    credits = credits if isinstance(credits, str) and re.fullmatch(r"x[0-9]+(?:\.[0-9]+)?", credits) else ""
    promotions = model.get("promotions") or []
    now = int(time.time() * 1000)
    free = any(p.get("start", 0) <= now < p.get("end", 0) and p.get("factor") == 0 for p in promotions)
    free = free or (billing.get("free") is True and not promotions)
    if free:
        credits = "x0.00"
    elif promotions and credits == "x0.00":
        credits = ""
    return {"id": code, "name": name, "provider": provider, "account": account,
            "credits": credits, "free": free, "key": json.dumps([provider, account, code], ensure_ascii=False, separators=(",", ":"))}


def desktop_groups(home):
    patch = yaml.safe_load((home / "profiles/desktop/cordis.patch.yml").read_text(encoding="utf-8-sig"))
    configs = {row["id"]: row.get("config", {}) for row in (patch or []) if isinstance(row, dict) and "id" in row}
    muted_channels, muted_models = set(), set()
    for plugin in ("dsh-connect", "dsh-connect-workbuddy"):
        config = configs.get(plugin, {})
        muted_channels.update(config.get("disabledChannels", []))
        muted_models.update(config.get("disabledModels", []))
    channels = read_json(home / "connect-channels.json", {}).get("channels", [])
    groups = []
    for channel in channels:
        provider = channel.get("id", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", provider):
            continue
        label = channel.get("displayName") or provider
        entries = read_json(home / f".{provider}-catalog.json", {}).get("entries", {})
        for entry_id, entry in entries.items():
            account = hashlib.sha256(entry_id.encode()).hexdigest()[:16]
            rows = []
            for model in entry.get("models", []):
                row = model_row(model, provider, account)
                row["disabled"] = provider in muted_channels or f"{provider}/{row['id']}" in muted_models
                rows.append(row)
            groups.append({"provider": provider, "label": f"{label} · 账号 {account[:6]}" if len(entries) > 1 else label,
                           "updated_at": entry.get("fetchedAtMs"), "models": rows})
        if not entries:
            groups.append({"provider": provider, "label": label, "models": [],
                           "message": "渠道已登记，DSH 尚未提供账号模型目录。"})
    return configs.get("agent-default-model", {}), groups


def trae_bridge_catalog():
    from desktop_executor_client import configured
    try:
        client = configured()
        return client.trae_catalog() if client is not None else {}
    except (OSError, TypeError, ValueError):
        return {}


def trae_groups(home):
    """The TRAE connector's live account catalog, when it declares itself ready.

    ``.trae-connect-state.json`` is the connector's own periodic snapshot and is
    newer than any cached catalog file, so its model id list wins; a name is
    only taken from the validated local catalog, otherwise the id stands in.
    ``ready``/``provider``/``product`` must all agree before anything is shown.
    """
    live = trae_bridge_catalog()
    account = live.get("account")
    rows = live.get("models")
    if (live.get("ready") is True and live.get("product") == "cn"
            and isinstance(account, str) and re.fullmatch(r"[a-f0-9]{16}", account)
            and isinstance(rows, list)):
        models = {}
        for row in rows:
            if (isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
                    and isinstance(row.get("name"), str) and row["name"].strip()):
                models[row["id"]] = model_row(row, "trae", account)
        return {"provider": "trae", "label": "TRAE · 当前账号", "models": list(models.values()),
                "source": "desktop-bridge", "current_account": True,
                "message": "使用 DSH 当前 TRAE 账号派发。"}
    state = read_json(home / ".trae-connect-state.json", None)
    if not isinstance(state, dict) or state.get("ready") is not True:
        return None
    if state.get("provider") != "trae" or state.get("product") != "cn":
        return None
    ids = [code for code in state.get("models") or [] if isinstance(code, str) and code]
    if not ids:
        return None
    names = {}
    catalog = read_json(home / ".trae-catalog.json", {})
    entries = catalog.get("models") or catalog.get("entries") or [] if isinstance(catalog, dict) else []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            names[entry["id"]] = entry.get("name") or entry["id"]
    rows = [dict(model_row({"id": code, "name": names.get(code, code)}, "trae", "state"),
                 disabled=True, dispatch_note="工作台暂未接通") for code in ids]
    return {"provider": "trae", "label": "TRAE · 当前账号", "models": rows,
            "updated_at": state.get("updatedAt") or state.get("at"),
            "source": "trae-connect-state", "account": "state",
            "identity_source": "connector-state", "current_account": False,
            "message": f"模型来自 TRAE 连接器实时状态（{len(rows)} 项以状态文件为准）。"
                       "工作台暂无经实测的 TRAE 账号绑定证明，这些模型只展示、不可派发；"
                       "独立 TRAE CLI 是另一个入口，未在此验证。"}


def snapshot(home=None):
    home = configured_home() if home is None else Path(home)
    groups = read_json(STATE / NATIVE, [])
    message = ""
    try:
        default, desktop = desktop_groups(home)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, yaml.YAMLError):
        default, desktop = {}, []
        message = "DSH 桌面渠道目录暂时不可读。"
    groups = [*groups, *desktop]
    try:
        trae = trae_groups(home)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        trae = None
    if trae:
        groups = [group for group in groups if group["provider"] != "trae"]
        groups.append(trae)
    else:
        for group in groups:
            if group["provider"] == "trae":
                for model in group["models"]:
                    model["disabled"] = True
    models = [model for group in groups for model in group["models"]]
    current = next((model for model in models if (model["provider"], model["id"]) ==
                    (default.get("provider"), default.get("model"))), None)
    chosen = read_json(STATE / SELECTION, {}).get("key")
    effective = chosen or (current and current["key"])
    selected = next((row for row in models if row["key"] == effective and not row.get("disabled")), None)
    ambiguous = selected is not None and not _workbuddy_account(selected) and not unique_account(models, selected)
    dispatchable = selected is not None and not ambiguous
    if ambiguous:
        message = endpoint_readiness.reason("dsh_native_account_ambiguous")["detail"]
    elif chosen and not dispatchable and not message:
        message = "所选模型缺失、已停用或存在多个缓存账号，无法唯一对应桌面模型路由。"
    return {"groups": groups, "current": current, "selected": chosen,
            "quota_fallback": quota_fallback_default(models),
            "can_dispatch": dispatchable, "account_ambiguous": ambiguous, "message": message}


def unique_account(models, selected):
    return sum(not row.get("disabled") and (row["provider"], row["id"]) ==
               (selected["provider"], selected["id"]) for row in models) == 1


def _workbuddy_account(row):
    return bool(re.fullmatch(r"workbuddy\d*", row["provider"]) and
                re.fullmatch(r"[a-f0-9]{16}", row.get("account", "")))


def selected_model_from(groups, chosen):
    rows = [row for group in groups for row in group["models"] if not row.get("disabled")]
    model = next((row for row in rows if row["key"] == chosen), None)
    if model is None or (not _workbuddy_account(model) and not unique_account(rows, model)):
        return None
    trae = model["provider"] == "trae"
    if trae and not re.fullmatch(r"[a-f0-9]{16}", model.get("account", "")):
        return None
    return {
        "id": "dsh-desktop-" + hashlib.sha256(chosen.encode()).hexdigest()[:24],
        "name": f'{model["provider"]} / {model["name"]}', "provider": PROVIDER,
        "model": model["id"], "default_agent": "dsh", "enabled": True, "api_base": "",
        "agent_preset": "standard", "native_selection": {
            "key": chosen, "provider": model["provider"], "model": model["id"],
            **({"account": model["account"]} if trae or _workbuddy_account(model) else {}),
        },
    }


def selected_model():
    data = snapshot()
    current = data["current"]
    return selected_model_from(data["groups"], data["selected"] or (current and current["key"]))


def task_candidates(data=None):
    groups = (snapshot() if data is None else data)['groups']
    candidates = {}
    for group in groups:
        for row in group['models']:
            model = selected_model_from(groups, row['key'])
            if model:
                candidates[model['id']] = model
    return candidates


def public_task_candidates(data=None):
    return [{key: model[key] for key in ('id', 'name', 'model', 'provider', 'enabled')}
            for model in task_candidates(data).values()]


def task_candidate(model_id):
    model = task_candidates().get(model_id)
    if model is None:
        raise ValueError('DSH 额度候选已停用、账号有歧义或不在当前目录：' + model_id)
    return model


def validate_dispatch(model, settings, *, task_candidate_id=None):
    current = task_candidate(task_candidate_id) if task_candidate_id else selected_model()
    if current is None or model.get("native_selection") != current["native_selection"]:
        raise ValueError("DSH 原生账号或模型选择已变更，请重新选择")
    limit_codes = endpoint_readiness.dsh_native_limit_codes(settings)
    if limit_codes:
        message = " ".join(endpoint_readiness.reason(code)["detail"] for code in limit_codes)
        raise endpoint_readiness.DiagnosticError(limit_codes[0], message)
    if not settings.get("paid_allowed"):
        raise ValueError("DSH 原生账户用量未知，需要开启付费执行授权")


def quota_fallback_default(models):
    """Ordered DSH candidates used when the primary model reports QUOTA.

    The saved list is filtered against the live catalog so a stale entry can
    never be dispatched: a model removed from the catalog, disabled in DSH, or
    no longer resolvable drops out silently instead of blocking every task.
    """
    saved = read_json(STATE / QUOTA_FALLBACK, {}).get("ids")
    if not isinstance(saved, list):
        return []
    live = {row["key"]: row for row in models}
    return [key for key in saved if isinstance(key, str) and key in live and not live[key].get("disabled")]


def quota_fallback_models(models, keys):
    """Public projection of the saved candidates, in saved order."""
    live = {row["key"]: row for row in models}
    return [{"key": key, "id": live[key]["id"], "name": live[key]["name"], "provider": live[key]["provider"]}
            for key in keys if key in live]


def save_quota_fallback(keys):
    """Persist the ordered candidate list after validating every key."""
    if not isinstance(keys, list) or len(keys) > 5:
        raise ValueError("额度候选最多 5 个，需要按顺序提供模型键")
    if any(not isinstance(key, str) or not key for key in keys):
        raise ValueError("额度候选需要按顺序填写模型键")
    if len(keys) != len(set(keys)):
        raise ValueError("额度候选不能重复")
    if keys:
        live = {row["key"] for group in snapshot()["groups"] for row in group["models"]
                if not row.get("disabled")}
        missing = [key for key in keys if key not in live]
        if missing:
            raise ValueError("额度候选当前不可选，请刷新 DSH 目录：" + "、".join(missing[:3]))
    STATE.mkdir(parents=True, exist_ok=True)
    with registry.file_lock(STATE / "dsh-quota-fallback.lock"):
        registry.write_json(STATE / QUOTA_FALLBACK, {"ids": keys})
    return snapshot()


def select(key):
    if key is not None:
        if not isinstance(key, str) or not any(
                row["key"] == key and not row.get("disabled")
                for group in snapshot()["groups"] for row in group["models"]):
            raise ValueError("模型当前不可选，请刷新 DSH 目录。")
    STATE.mkdir(parents=True, exist_ok=True)
    with registry.file_lock(STATE / "dsh-account-selection.lock"):
        registry.write_json(STATE / SELECTION, {"key": key})
    return snapshot()


def refresh_native():
    executable = runtime_paths.dsh_executable()
    cli = runtime_paths.dsh_cli(executable) if executable else None
    if not executable or not cli:
        raise ValueError("找不到本机 DSH 执行程序。")
    events = queue.Queue()
    env = dict(os.environ, DSH_HOME=str(configured_home()), ELECTRON_RUN_AS_NODE="1")
    with tempfile.TemporaryDirectory(prefix="dsh-model-catalog-") as project:
        with subprocess.Popen([str(executable), "--expose-internals", str(cli), "--profile", "acp"],
                              cwd=project, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            def receive():
                for line in process.stdout:
                    try:
                        events.put(json.loads(line))
                    except ValueError:
                        pass

            threading.Thread(target=receive, daemon=True).start()

            def call(request_id, method, params):
                message = dict(jsonrpc="2.0", id=request_id, method=method, params=params)
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    try:
                        reply = events.get(timeout=max(.01, deadline - time.monotonic()))
                    except queue.Empty:
                        break
                    if isinstance(reply, dict) and reply.get("id") == request_id:
                        if "result" not in reply:
                            raise ValueError("DSH 拒绝读取账号模型。")
                        return reply["result"]
                raise ValueError("读取 DSH 账号模型超时。")

            try:
                call(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
                session = call(2, "session/new", {"cwd": project, "mcpServers": []})
                groups = []
                for config in session.get("configOptions", []) or []:
                    if config.get("id") != "model":
                        continue
                    for group in config.get("options") or []:
                        for option in group.get("options", [group]):
                            provider, code = json.loads(option["value"])
                            existing = next((item for item in groups if item["provider"] == provider), None)
                            if existing is None:
                                existing = {"provider": provider, "label": group.get("name", provider),
                                            "updated_at": int(time.time() * 1000), "models": []}
                                groups.append(existing)
                            existing["models"].append(model_row({"id": code, "name": option["name"]}, provider))
                if not groups:
                    raise ValueError("DSH 没有公布账号模型选项。")
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=4)
    STATE.mkdir(parents=True, exist_ok=True)
    with registry.file_lock(STATE / "dsh-acp-models.lock"):
        registry.write_json(STATE / NATIVE, groups)
    return snapshot()
