"""EcoFlow cloud helpers: request signing, the REST calls, and the controller-side logic.

Functions only (no classes). `ctrl` is the plugin's Controller node.
Nothing here ever logs the Access Key or Secret Key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import threading
import time

import requests
import udi_interface

LOGGER = udi_interface.LOGGER

LIST_PATH = "/iot-open/sign/device/list"
QUOTA_ALL_PATH = "/iot-open/sign/device/quota/all"
QUOTA_SET_PATH = "/iot-open/sign/device/quota"

REGION_HOSTS = {
    "global": "https://api.ecoflow.com",
    "us": "https://api.ecoflow.com",
    "na_apac": "https://api-a.ecoflow.com",
    "eu": "https://api-e.ecoflow.com",
}
AUTO_ORDER = [
    "https://api.ecoflow.com",
    "https://api-a.ecoflow.com",
    "https://api-e.ecoflow.com",
]
SKIP_RETRY_SECONDS = 600
NAMES_TO_LOG = 120
# Seconds to wait after creating a node before sending all of its values once more,
# forced. The first readings can be published before the platform has finished adding
# the node, in which case they are lost and later unchanged values are never re-sent.
FIRST_REPORT_DELAY = 5.0


# ---------------------------------------------------------------- signing

def _flatten(obj, prefix=""):
    """Flatten nested dicts/lists into {'a.b': v, 'c[0]': v} for the signature string."""
    items = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = "%s.%s" % (prefix, k) if prefix else str(k)
            items.update(_flatten(v, key))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            items.update(_flatten(v, "%s[%d]" % (prefix, i)))
    else:
        items[prefix] = obj
    return items


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def build_sign_string(params, access_key, nonce, timestamp):
    flat = _flatten(params) if params else {}
    base = "&".join("%s=%s" % (k, _fmt(v)) for k, v in sorted(flat.items()))
    tail = "accessKey=%s&nonce=%s&timestamp=%s" % (access_key, nonce, timestamp)
    return "%s&%s" % (base, tail) if base else tail


def signed_headers(access_key, secret_key, params):
    """Signing headers only. Do NOT add Content-Type here: EcoFlow answers a signed GET
    that carries 'Content-Type: application/json' with error 8521 (signature is wrong).
    requests adds the JSON content type itself when a PUT is sent with json=."""
    nonce = str(random.randint(100000, 999999))
    timestamp = str(int(time.time() * 1000))
    to_sign = build_sign_string(params, access_key, nonce, timestamp)
    sign = hmac.new(secret_key.encode("utf-8"), to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "accessKey": access_key,
        "nonce": nonce,
        "timestamp": timestamp,
        "sign": sign,
    }


# ---------------------------------------------------------------- HTTP

def request(host, access_key, secret_key, method, path, params=None, body=None):
    """One signed call. Returns {'ok': True, 'data': ...} or {'ok': False, 'error': str, ...}."""
    signed = params if method == "GET" else body
    headers = signed_headers(access_key, secret_key, signed)
    try:
        if method == "GET":
            r = requests.get(host + path, params=params, headers=headers, timeout=15)
        else:
            r = requests.put(host + path, json=body, headers=headers, timeout=15)
    except requests.RequestException as ex:
        return {"ok": False, "network": True,
                "error": "cannot reach %s (%s)" % (host, ex.__class__.__name__)}
    try:
        j = r.json()
    except ValueError:
        return {"ok": False, "error": "HTTP %s from %s with a reply that is not JSON" % (r.status_code, host)}
    if not isinstance(j, dict):
        return {"ok": False, "error": "unexpected reply from %s" % host}
    code = str(j.get("code", ""))
    if code == "0":
        return {"ok": True, "data": j.get("data")}
    return {"ok": False, "code": code,
            "error": "EcoFlow error %s: %s" % (code, j.get("message", ""))}


# ---------------------------------------------------------------- state

def _persist_file(ctrl):
    return os.path.join(ctrl.persist_dir, "ecoflow_devices.json")


def _load_known(ctrl):
    try:
        with open(_persist_file(ctrl), "r") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_known(ctrl):
    ef = ensure_state(ctrl)
    path = _persist_file(ctrl)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as fh:
            json.dump(ef["known"], fh)
        os.replace(tmp, path)
    except OSError as ex:
        LOGGER.error("Could not save EcoFlow device list: %s", ex)


def ensure_state(ctrl):
    if not hasattr(ctrl, "ef"):
        ctrl.ef = {
            "cfg": {"access_key": "", "secret_key": "", "region": "auto"},
            "host": None,
            "units": {},
            "known": _load_known(ctrl),
            "skipped": {},
            "started": False,
            "stopping": False,
            "lock": threading.Lock(),
        }
    return ctrl.ef


def has_keys(ctrl):
    cfg = ensure_state(ctrl)["cfg"]
    return bool(cfg["access_key"] and cfg["secret_key"])


def _notice(ctrl, key, text):
    try:
        if text:
            ctrl.poly.Notices[key] = text
        else:
            ctrl.poly.Notices.delete(key)
    except Exception:
        pass


def set_config(ctrl, params):
    ef = ensure_state(ctrl)
    params = params or {}
    new = {
        "access_key": str(params.get("access_key", "") or "").strip(),
        "secret_key": str(params.get("secret_key", "") or "").strip(),
        "region": str(params.get("region", "auto") or "auto").strip() or "auto",
    }
    if new != ef["cfg"]:
        ef["host"] = None
        ef["skipped"].clear()
    ef["cfg"] = new
    if has_keys(ctrl):
        _notice(ctrl, "keys", None)
    else:
        _notice(ctrl, "keys", "Enter your EcoFlow Access Key and Secret Key on this plugin's setup page, then press Discover.")


def _hosts(ef):
    region = ef["cfg"]["region"].lower()
    if region.startswith("https://"):
        return [region.rstrip("/")]
    if region in REGION_HOSTS:
        return [REGION_HOSTS[region]]
    return list(AUTO_ORDER)


def call(ctrl, method, path, params=None, body=None):
    """Signed call to the right EcoFlow server. Until a server has accepted the keys,
    every candidate server is tried in turn; after that only the working one is used."""
    ef = ensure_state(ctrl)
    cfg = ef["cfg"]
    hosts = [ef["host"]] if ef["host"] else _hosts(ef)
    last = {"ok": False, "error": "no EcoFlow server tried"}
    for host in hosts:
        res = request(host, cfg["access_key"], cfg["secret_key"], method, path, params, body)
        if res["ok"]:
            if ef["host"] != host:
                ef["host"] = host
                LOGGER.info("Using EcoFlow server %s", host)
            return res
        last = res
        if res.get("network") and ef["host"]:
            break
    return last


def quota_all(ctrl, sn):
    """All current readings for one device as a flat {'pd.soc': value} dict, or None."""
    res = call(ctrl, "GET", QUOTA_ALL_PATH, params={"sn": sn})
    if not res["ok"]:
        LOGGER.warning("EcoFlow ...%s: reading failed: %s", sn[-4:], res.get("error"))
        return None
    data = res.get("data")
    if not isinstance(data, dict) or not data:
        return None
    return _flatten(data)


# ---------------------------------------------------------------- nodes

def _first_report(ctrl, node):
    """Runs a few seconds after a node is created: re-read the station and send every
    value, forced, so nothing is left at the default 0."""
    try:
        if ensure_state(ctrl)["stopping"]:
            return
        node.refresh(force=True)
    except Exception:
        LOGGER.exception("EcoFlow first report failed")


def add_unit(ctrl, sn, model, name):
    import ecoflow_unit
    ef = ensure_state(ctrl)
    if sn in ef["units"]:
        return ef["units"][sn]
    address = ctrl.poly.getValidAddress("ef" + sn[-12:].lower())
    node_name = ctrl.poly.getValidName(name)
    node = ecoflow_unit.EcoFlowUnit(ctrl.poly, ctrl.address, address, node_name, sn, model, ctrl)
    ctrl.poly.addNode(node)
    ef["units"][sn] = node
    ef["known"][sn] = {"model": model, "name": name}
    save_known(ctrl)
    LOGGER.info("Added EcoFlow %s node '%s' (...%s)", ecoflow_unit.MODELS[model]["label"], node_name, sn[-4:])
    timer = threading.Timer(FIRST_REPORT_DELAY, _first_report, args=(ctrl, node))
    timer.daemon = True
    timer.start()
    return node


def restore_known(ctrl):
    import ecoflow_unit
    ef = ensure_state(ctrl)
    for sn, info in list(ef["known"].items()):
        if isinstance(info, dict) and info.get("model") in ecoflow_unit.MODELS:
            add_unit(ctrl, sn, info["model"], info.get("name") or sn[-4:])


def _truthy(v):
    return str(v).strip().lower() in ("1", "true", "online")


def _maybe_add(ctrl, sn, device, online):
    import ecoflow_unit
    ef = ensure_state(ctrl)
    known = ef["known"].get(sn) if isinstance(ef["known"].get(sn), dict) else None
    model = known.get("model") if known else None
    if model not in ecoflow_unit.MODELS:
        model = None
    if not model:
        last = ef["skipped"].get(sn)
        if last and time.time() - last < SKIP_RETRY_SECONDS:
            return None
        if not online:
            LOGGER.info("EcoFlow ...%s is offline; its model can only be identified while it is online.", sn[-4:])
            return None
        q = quota_all(ctrl, sn)
        model = ecoflow_unit.detect_model(q) if q else None
        if not model:
            ef["skipped"][sn] = time.time()
            LOGGER.warning(
                "EcoFlow ...%s is not a supported model (supported: Delta 2, Delta Max) or returned no readings. Reading names seen (%d): %s",
                sn[-4:], len(q) if q else 0, sorted(q)[:NAMES_TO_LOG] if q else "none")
            return None
    label = ecoflow_unit.MODELS[model]["label"]
    name = device.get("deviceName") or (known or {}).get("name") or "%s %s" % (label, sn[-4:])
    return add_unit(ctrl, sn, model, str(name))


def refresh(ctrl, add_new=True, force=False):
    """List the account's devices, add nodes for new supported ones, update every node."""
    ef = ensure_state(ctrl)
    if ef["stopping"] or not has_keys(ctrl):
        return
    if not ef["lock"].acquire(False):
        return
    try:
        if force:
            ef["skipped"].clear()
        res = call(ctrl, "GET", LIST_PATH)
        if not res["ok"]:
            LOGGER.error("EcoFlow device list failed: %s", res.get("error"))
            _notice(ctrl, "cloud",
                    "EcoFlow cloud problem: %s. Check the Access Key, Secret Key and Region on the plugin's setup page." % res.get("error"))
            for node in list(ef["units"].values()):
                node.setDriver("ONLINE", 0)
            return
        _notice(ctrl, "cloud", None)
        data = res.get("data")
        devices = data if isinstance(data, list) else []
        seen = set()
        for device in devices:
            if not isinstance(device, dict):
                continue
            sn = str(device.get("sn") or "").strip()
            if not sn:
                continue
            seen.add(sn)
            online = _truthy(device.get("online", 1))
            node = ef["units"].get(sn)
            if node is None:
                if not add_new:
                    continue
                node = _maybe_add(ctrl, sn, device, online)
                if node is None:
                    continue
            if online:
                q = quota_all(ctrl, sn)
                if q:
                    node.update(q, True)
            else:
                node.setDriver("ONLINE", 0)
        for sn, node in list(ef["units"].items()):
            if sn not in seen:
                node.setDriver("ONLINE", 0)
    finally:
        ef["lock"].release()
