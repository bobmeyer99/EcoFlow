"""EcoFlow power-station node (Delta 2 and Delta Max).

Reading names and command formats come from the Apache-2.0 tolwi/hassio-ecoflow-cloud
device docs (DELTA_2.md, DELTA_MAX.md).
"""

from __future__ import annotations

import threading

import udi_interface

import ecoflow_api

LOGGER = udi_interface.LOGGER


def _cmd_delta2(which, v):
    if which == "ac":
        return {"moduleType": 5, "operateType": "acOutCfg",
                "params": {"enabled": v, "out_voltage": -1, "out_freq": 255, "xboost": 255}}
    if which == "usb":
        return {"moduleType": 1, "operateType": "dcOutCfg", "params": {"enabled": v}}
    return {"moduleType": 5, "operateType": "mpptCar", "params": {"enabled": v}}


def _cmd_deltamax(which, v):
    ids = {"ac": 66, "usb": 34, "dc": 81}
    return {"moduleType": 0, "operateType": "TCP", "params": {"enabled": v, "id": ids[which]}}


MODELS = {
    "delta2": {
        "label": "Delta 2",
        "detect": ["bms_bmsStatus.soc", "bms_emsStatus.lcdShowSoc"],
        "soc": ["bms_emsStatus.lcdShowSoc", "bms_bmsStatus.soc"],
        "in": "pd.wattsInSum",
        "out": "pd.wattsOutSum",
        "solar": "mppt.inWatts",
        "chg": "bms_emsStatus.chgRemainTime",
        "dsg": "bms_emsStatus.dsgRemainTime",
        "ac": "mppt.cfgAcEnabled",
        "usb": "pd.dcOutState",
        "dc": "pd.carState",
        "cmd": _cmd_delta2,
    },
    "deltamax": {
        "label": "Delta Max",
        "detect": ["bmsMaster.soc", "ems.lcdShowSoc"],
        "soc": ["ems.lcdShowSoc", "bmsMaster.soc"],
        "in": "pd.wattsInSum",
        "out": "pd.wattsOutSum",
        "solar": "mppt.inWatts",
        "chg": "ems.chgRemainTime",
        "dsg": "ems.dsgRemainTime",
        "ac": "inv.cfgAcEnabled",
        "usb": "pd.dcOutState",
        "dc": "mppt.carState",
        "cmd": _cmd_deltamax,
    },
}

SWITCH_DRIVERS = {"ac": "AC_OUT", "usb": "USB_OUT", "dc": "DC_OUT"}


def detect_model(q):
    """Work out the model from the reading names the device reports, or None."""
    if not q:
        return None
    for model, m in MODELS.items():
        if any(k in q for k in m["detect"]):
            return model
    return None


def _num(q, keys):
    for k in keys:
        if k in q:
            try:
                return float(q[k])
            except (TypeError, ValueError):
                continue
    return None


def split_minutes(v):
    """Split a number of minutes into (hours, minutes), e.g. 10494 -> (174, 54).
    Negative values are treated as 0."""
    total = max(0, int(round(v)))
    return total // 60, total % 60


class EcoFlowUnit(udi_interface.Node):
    id = "ecoflow_unit"
    drivers = [
        {"driver": "ST", "value": 0, "uom": 51},
        {"driver": "CPW", "value": 0, "uom": 73},
        {"driver": "IN_WATTS", "value": 0, "uom": 73},
        {"driver": "SOLAR_WATTS", "value": 0, "uom": 73},
        {"driver": "CHG_HOURS", "value": 0, "uom": 20},
        {"driver": "CHG_MINS", "value": 0, "uom": 45},
        {"driver": "DSG_HOURS", "value": 0, "uom": 20},
        {"driver": "DSG_MINS", "value": 0, "uom": 45},
        {"driver": "AC_OUT", "value": 0, "uom": 25},
        {"driver": "USB_OUT", "value": 0, "uom": 25},
        {"driver": "DC_OUT", "value": 0, "uom": 25},
        {"driver": "ONLINE", "value": 0, "uom": 25},
    ]

    def __init__(self, polyglot, primary, address, name, sn, model, ctrl):
        super().__init__(polyglot, primary, address, name)
        self.sn = sn
        self.model = model
        self.ctrl = ctrl
        self._warned_soc = False

    def update(self, q, online=True, force=False):
        """Apply one set of readings (flat dict) to this node's values.

        force=True sends every value even if it looks unchanged. Needed right after a node
        is created, and for Query, because an unchanged value is otherwise never re-sent."""
        self.setDriver("ONLINE", 1 if online else 0, force=force)
        if not online:
            return
        m = MODELS[self.model]
        soc = _num(q, m["soc"])
        if soc is None:
            if not self._warned_soc:
                self._warned_soc = True
                LOGGER.warning("EcoFlow ...%s: no battery level in the readings. Names seen (%d): %s",
                               self.sn[-4:], len(q), sorted(q)[:ecoflow_api.NAMES_TO_LOG])
        else:
            self.setDriver("ST", int(round(soc)), force=force)
        for driver, key in (("CPW", "out"), ("IN_WATTS", "in"), ("SOLAR_WATTS", "solar")):
            v = _num(q, [m[key]])
            if v is not None:
                self.setDriver(driver, int(round(v)), force=force)
        # EcoFlow reports time to full / time to empty in minutes; show hours and minutes.
        for prefix, key in (("CHG", "chg"), ("DSG", "dsg")):
            v = _num(q, [m[key]])
            if v is not None:
                hours, mins = split_minutes(v)
                self.setDriver(prefix + "_HOURS", hours, force=force)
                self.setDriver(prefix + "_MINS", mins, force=force)
        for which, driver in SWITCH_DRIVERS.items():
            v = _num(q, [m[which]])
            if v is not None:
                self.setDriver(driver, 1 if v else 0, force=force)

    def refresh(self, force=False):
        q = ecoflow_api.quota_all(self.ctrl, self.sn)
        if q:
            self.update(q, True, force)

    def _switch(self, which, value):
        payload = MODELS[self.model]["cmd"](which, value)
        payload["sn"] = self.sn
        res = ecoflow_api.call(self.ctrl, "PUT", ecoflow_api.QUOTA_SET_PATH, body=payload)
        if not res["ok"]:
            LOGGER.error("EcoFlow ...%s: %s output command failed: %s", self.sn[-4:], which, res.get("error"))
            return
        self.setDriver(SWITCH_DRIVERS[which], value)
        timer = threading.Timer(4.0, self.refresh)
        timer.daemon = True
        timer.start()

    def ac_on(self, *args, **kwargs):
        self._switch("ac", 1)

    def ac_off(self, *args, **kwargs):
        self._switch("ac", 0)

    def usb_on(self, *args, **kwargs):
        self._switch("usb", 1)

    def usb_off(self, *args, **kwargs):
        self._switch("usb", 0)

    def dc_on(self, *args, **kwargs):
        self._switch("dc", 1)

    def dc_off(self, *args, **kwargs):
        self._switch("dc", 0)

    def query(self, *args, **kwargs):
        threading.Thread(target=self.refresh, kwargs={"force": True}, daemon=True).start()

    commands = {
        "ACON": ac_on,
        "ACOFF": ac_off,
        "USBON": usb_on,
        "USBOFF": usb_off,
        "DCON": dc_on,
        "DCOFF": dc_off,
        "QUERY": query,
    }
