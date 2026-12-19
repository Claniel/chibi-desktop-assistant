"""Звукови устройства на Windows: кое е по подразбиране и „Listen to this device“ (микрофон → виртуален кабел).

Ползва вградения в Windows IPolicyConfig (същото, което прави прозорецът Sound в контролния панел)."""

from __future__ import annotations

import ctypes
import logging
from ctypes import HRESULT, POINTER, c_int, c_void_p, c_wchar_p

import comtypes
from comtypes import COMMETHOD, GUID, IUnknown

log = logging.getLogger("pixie.audio_route")


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_ulong)]


class _PV_UNION(ctypes.Union):
    _fields_ = [("boolVal", ctypes.c_short), ("pwszVal", c_wchar_p), ("ulVal", ctypes.c_ulong)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("u", _PV_UNION), ("pad", ctypes.c_void_p)]


VT_BOOL, VT_LPWSTR = 11, 31
LISTEN_KEY = "{24DBB0FC-9311-4B3D-9CF0-18FF155639D4}"   # pid 1 = „Listen to this device“, pid 0 = към кое устройство


class IPolicyConfig(IUnknown):
    _iid_ = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetMixFormat", (["in"], c_wchar_p), (["out"], POINTER(c_void_p))),
        COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], c_wchar_p), (["in"], c_int), (["out"], POINTER(c_void_p))),
        COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], c_wchar_p)),
        COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], c_wchar_p), (["in"], c_void_p), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], c_wchar_p), (["in"], c_int), (["out"], POINTER(ctypes.c_longlong)), (["out"], POINTER(ctypes.c_longlong))),
        COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], c_wchar_p), (["in"], POINTER(ctypes.c_longlong))),
        COMMETHOD([], HRESULT, "GetShareMode", (["in"], c_wchar_p), (["out"], POINTER(c_void_p))),
        COMMETHOD([], HRESULT, "SetShareMode", (["in"], c_wchar_p), (["in"], c_void_p)),
        COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], c_wchar_p), (["in"], c_int), (["in"], POINTER(PROPERTYKEY)), (["in"], POINTER(PROPVARIANT))),
        COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], c_wchar_p), (["in"], c_int), (["in"], POINTER(PROPERTYKEY)), (["in"], POINTER(PROPVARIANT))),
        COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p), (["in"], c_int)),
        COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], c_wchar_p), (["in"], c_int)),
    ]


CLSID_PolicyConfig = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")


def _policy():
    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    return comtypes.CoCreateInstance(CLSID_PolicyConfig, IPolicyConfig, comtypes.CLSCTX_ALL)


def endpoints() -> list[dict]:
    """[{id, name, flow: 'render'|'capture', state}] – само активните."""
    import warnings
    from pycaw.pycaw import AudioUtilities
    out = []
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for d in AudioUtilities.GetAllDevices():
            try:
                if str(d.state) not in ("AudioDeviceState.Active", "1"):
                    continue
                flow = "capture" if "{0.0.1." in d.id else "render"
                out.append({"id": d.id, "name": d.FriendlyName or "", "flow": flow})
            except Exception:
                continue
    return out


def find(name_part: str, flow: str) -> dict | None:
    low = (name_part or "").strip().lower()
    if not low:
        return None                  # празното име се съдържа във всяко – не избираме случайно устройство
    for e in endpoints():
        if e["flow"] == flow and low in e["name"].lower():
            return e
    return None


def set_default(device_id: str) -> None:
    pol = _policy()
    for role in (0, 1, 2):        # конзола, мултимедия, комуникации
        pol.SetDefaultEndpoint(device_id, role)


def set_listen(capture_id: str, render_id: str | None, on: bool = True) -> None:
    """„Listen to this device“ на микрофона, пуснат към render_id (напр. CABLE Input)."""
    pol = _policy()
    if render_id:
        k0 = PROPERTYKEY(GUID(LISTEN_KEY), 0)
        v0 = PROPVARIANT()
        v0.vt = VT_LPWSTR
        v0.u.pwszVal = render_id
        pol.SetPropertyValue(capture_id, 0, ctypes.byref(k0), ctypes.byref(v0))
    k1 = PROPERTYKEY(GUID(LISTEN_KEY), 1)
    v1 = PROPVARIANT()
    v1.vt = VT_BOOL
    v1.u.boolVal = -1 if on else 0
    pol.SetPropertyValue(capture_id, 0, ctypes.byref(k1), ctypes.byref(v1))
