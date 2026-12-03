"""闸门：WFP（Windows 过滤平台）里闸门自己的提供者、子层和过滤器。

为什么不用 Windows 防火墙规则：实测它拦不住到 127.0.0.1 的连接，WFP 自己加的过滤器能拦。
每个 Claude 程序，IPv4、IPv6 两层各有：
  阻止（持久，权重低）：这个程序的所有出站连接一律拒绝，重启还在；
  放行（动态，权重高）：只放行本机地址和 Clash 的 fake-ip 段。放行过滤器属于后台程序的会话，
  后台程序退出、崩溃、被结束时 Windows 自动删掉它们，剩下的阻止过滤器让 Claude 断网。
同一子层里权重高的先匹配，所以放行在时 Claude 只能经 Clash 联网，不在时一个连接也建不起来。
"""
from __future__ import annotations

import ctypes
import ipaddress
import os
import uuid
from ctypes import POINTER, Structure, Union, byref, c_uint8, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar_p
from dataclasses import dataclass
from typing import Any, Iterator

PROVIDER_KEY = uuid.UUID("3f6c2b1e-6a0d-4c51-9a87-2d6f0b9e7c41")
SUBLAYER_KEY = uuid.UUID("9d1e4a72-3b5c-4f08-8e61-7c2a5d9f0b13")
KEY_NAMESPACE = uuid.UUID("c4a8e2d0-1f37-4b6e-9d52-80e1f6a3b7c9")
NAME = "claude-antiban 网络闸门"
LAYERS = {"v4": "c38d57d1-05a7-4c33-904f-7fbceee60e82",   # FWPM_LAYER_ALE_AUTH_CONNECT_V4
          "v6": "4a72393b-319f-44bc-84c3-ba54dcb3b6b4"}   # FWPM_LAYER_ALE_AUTH_CONNECT_V6
COND_APP_ID = "d78e1e87-8644-4ea5-9437-d809ecefc971"
COND_REMOTE_ADDRESS = "b235ae9a-1d64-49b8-a44c-5ff3d9095045"
LOOPBACK = {"v4": ipaddress.ip_network("127.0.0.0/8"), "v6": ipaddress.ip_network("::1/128")}
WEIGHT_BLOCK, WEIGHT_PERMIT = 1, 10
SUBLAYER_WEIGHT = 0x8000

FWP_UINT8, FWP_BYTE_BLOB_TYPE, FWP_V4_ADDR_MASK, FWP_V6_ADDR_MASK = 1, 12, 0x100, 0x101
FWP_MATCH_EQUAL = 0
FWP_ACTION_BLOCK, FWP_ACTION_PERMIT = 0x1001, 0x1002
FLAG_PERSISTENT = 0x1          # 提供者、子层、过滤器通用
SESSION_DYNAMIC = 0x1
RPC_C_AUTHN_WINNT = 10
ALREADY_EXISTS, NOT_FOUND_CODES = 0x80320009, {0x80320003, 0x80320005, 0x80320007, 0x80320008}
ENUM_BATCH = 512


class WfpError(OSError):
    def __init__(self, what: str, code: int):
        super().__init__(f"{what} 失败：0x{code & 0xFFFFFFFF:08X}")
        self.code = code & 0xFFFFFFFF


# ---------------------------------------------------------------- 纯函数（可测）

def describe(kind: str, app: str, path: str) -> str:
    return f"{kind}|{app}|{path}"


def parse_description(text: str | None) -> tuple[str, str, str] | None:
    parts = (text or "").split("|", 2)
    return (parts[0], parts[1], parts[2]) if len(parts) == 3 and parts[0] and parts[1] else None


def block_key(layer: str, app: str) -> uuid.UUID:
    """阻止过滤器的固定键：重复添加时 WFP 回"已存在"，不会叠出第二份。"""
    return uuid.uuid5(KEY_NAMESPACE, f"block|{layer}|{app.lower()}")


def permit_networks(fake: ipaddress.IPv4Network) -> list[tuple[str, str, ipaddress._BaseNetwork]]:
    """放行过滤器：(种类, 层, 网段)。"""
    return [("loopback", "v4", LOOPBACK["v4"]), ("loopback", "v6", LOOPBACK["v6"]), ("fake-ip", "v4", fake)]


# ---------------------------------------------------------------- ctypes 结构

class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16), ("Data4", c_uint8 * 8)]

    @classmethod
    def of(cls, value: uuid.UUID | str) -> "GUID":
        return cls.from_buffer_copy(uuid.UUID(str(value)).bytes_le)

    def uuid(self) -> uuid.UUID:
        return uuid.UUID(bytes_le=bytes(self))


class BLOB(Structure):
    _fields_ = [("size", c_uint32), ("data", POINTER(c_uint8))]


class V4Mask(Structure):
    _fields_ = [("addr", c_uint32), ("mask", c_uint32)]  # 主机字节序


class V6Mask(Structure):
    _fields_ = [("addr", c_uint8 * 16), ("prefixLength", c_uint8)]


class ValueUnion(Union):
    _fields_ = [("uint8", c_uint8), ("uint64", c_uint64), ("ptr", c_void_p)]


class VALUE(Structure):
    _fields_ = [("type", c_uint32), ("u", ValueUnion)]


class DISPLAY(Structure):
    _fields_ = [("name", c_wchar_p), ("description", c_wchar_p)]


class CONDITION(Structure):
    _fields_ = [("fieldKey", GUID), ("matchType", c_uint32), ("conditionValue", VALUE)]


class ACTION(Structure):
    _fields_ = [("type", c_uint32), ("filterType", GUID)]


class FilterContext(Union):
    _fields_ = [("rawContext", c_uint64), ("providerContextKey", GUID)]


class FILTER(Structure):
    _fields_ = [("filterKey", GUID), ("displayData", DISPLAY), ("flags", c_uint32), ("providerKey", POINTER(GUID)),
                ("providerData", BLOB), ("layerKey", GUID), ("subLayerKey", GUID), ("weight", VALUE),
                ("numFilterConditions", c_uint32), ("filterCondition", POINTER(CONDITION)), ("action", ACTION),
                ("context", FilterContext), ("reserved", POINTER(GUID)), ("filterId", c_uint64),
                ("effectiveWeight", VALUE)]


class SUBLAYER(Structure):
    _fields_ = [("subLayerKey", GUID), ("displayData", DISPLAY), ("flags", c_uint32), ("providerKey", POINTER(GUID)),
                ("providerData", BLOB), ("weight", c_uint16)]


class PROVIDER(Structure):
    _fields_ = [("providerKey", GUID), ("displayData", DISPLAY), ("flags", c_uint32), ("providerData", BLOB),
                ("serviceName", c_wchar_p)]


class SESSION(Structure):
    _fields_ = [("sessionKey", GUID), ("displayData", DISPLAY), ("flags", c_uint32), ("txnWaitTimeoutInMSec", c_uint32),
                ("processId", c_uint32), ("sid", c_void_p), ("username", c_wchar_p), ("kernelMode", c_uint32)]


def _api() -> Any:
    return ctypes.WinDLL("fwpuclnt.dll")


def app_id(path: str) -> str | None:
    """WFP 认的程序标识（小写的内核路径）；文件不存在返回 None。

    商店版应用目录挪到别的盘时，两种写法的路径算出的是同一个标识，所以拿它去重。
    """
    blob = POINTER(BLOB)()
    api = _api()
    if api.FwpmGetAppIdFromFileName0(c_wchar_p(path), byref(blob)):
        return None
    try:
        return bytes(blob.contents.data[:blob.contents.size]).decode("utf-16-le").rstrip("\x00")
    finally:
        api.FwpmFreeMemory0(byref(blob))


@dataclass(frozen=True)
class Ours:
    id: int
    kind: str          # block / loopback / fake-ip
    app: str           # app_id
    path: str
    persistent: bool


class Engine:
    """一个 WFP 会话。dynamic=True 时，这个会话加的东西在会话结束（包括进程退出）时自动删除。"""

    def __init__(self, dynamic: bool = False):
        self._api = _api()
        self._handle = c_void_p()
        self._keep: list[Any] = []  # 加过滤器时用到的缓冲区，调用期间不能被回收
        session = SESSION(flags=SESSION_DYNAMIC if dynamic else 0, displayData=DISPLAY(NAME, None))
        self._check(self._api.FwpmEngineOpen0(None, RPC_C_AUTHN_WINNT, None, byref(session), byref(self._handle)),
                    "打开 WFP")
        self.dynamic = dynamic

    def __enter__(self) -> "Engine":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._handle:
            self._api.FwpmEngineClose0(self._handle)
            self._handle = c_void_p()

    @staticmethod
    def _check(code: int, what: str, allowed: tuple[int, ...] = ()) -> None:
        if code and (code & 0xFFFFFFFF) not in allowed:
            raise WfpError(what, code)

    # -------------------------------------------------------------- 提供者和子层

    def ensure_base(self) -> None:
        provider = PROVIDER(providerKey=GUID.of(PROVIDER_KEY), displayData=DISPLAY(NAME, None), flags=FLAG_PERSISTENT)
        self._check(self._api.FwpmProviderAdd0(self._handle, byref(provider), None), "添加提供者", (ALREADY_EXISTS,))
        key = GUID.of(PROVIDER_KEY)
        sublayer = SUBLAYER(subLayerKey=GUID.of(SUBLAYER_KEY), displayData=DISPLAY(NAME, None),
                            flags=FLAG_PERSISTENT, providerKey=ctypes.pointer(key), weight=SUBLAYER_WEIGHT)
        self._check(self._api.FwpmSubLayerAdd0(self._handle, byref(sublayer), None), "添加子层", (ALREADY_EXISTS,))

    # -------------------------------------------------------------- 过滤器

    def _app_blob(self, path: str) -> POINTER(BLOB) | None:
        blob = POINTER(BLOB)()
        if self._api.FwpmGetAppIdFromFileName0(c_wchar_p(path), byref(blob)):
            return None
        return blob

    def _add(self, layer: str, conditions: list[CONDITION], action: int, weight: int, text: str,
             key: uuid.UUID | None, persistent: bool) -> int | None:
        array = (CONDITION * len(conditions))(*conditions)
        provider = GUID.of(PROVIDER_KEY)
        flt = FILTER(displayData=DISPLAY(NAME, text), flags=FLAG_PERSISTENT if persistent else 0,
                     providerKey=ctypes.pointer(provider), layerKey=GUID.of(LAYERS[layer]),
                     subLayerKey=GUID.of(SUBLAYER_KEY), numFilterConditions=len(conditions),
                     filterCondition=ctypes.cast(array, POINTER(CONDITION)))
        if key:
            flt.filterKey = GUID.of(key)
        flt.weight.type, flt.weight.u.uint8 = FWP_UINT8, weight
        flt.action.type = action
        new_id = c_uint64()
        code = self._api.FwpmFilterAdd0(self._handle, byref(flt), None, byref(new_id))
        self._check(code, "添加过滤器", (ALREADY_EXISTS,))
        return None if code else new_id.value

    def _app_condition(self, blob: Any) -> CONDITION:
        cond = CONDITION(fieldKey=GUID.of(COND_APP_ID), matchType=FWP_MATCH_EQUAL)
        cond.conditionValue.type = FWP_BYTE_BLOB_TYPE
        cond.conditionValue.u.ptr = ctypes.cast(blob, c_void_p)
        return cond

    def _address_condition(self, net: ipaddress._BaseNetwork) -> CONDITION:
        cond = CONDITION(fieldKey=GUID.of(COND_REMOTE_ADDRESS), matchType=FWP_MATCH_EQUAL)
        if net.version == 4:
            mask: Any = V4Mask(int(net.network_address), int(net.netmask))
            cond.conditionValue.type = FWP_V4_ADDR_MASK
        else:
            mask = V6Mask((c_uint8 * 16)(*net.network_address.packed), net.prefixlen)
            cond.conditionValue.type = FWP_V6_ADDR_MASK
        self._keep.append(mask)
        cond.conditionValue.u.ptr = ctypes.cast(ctypes.pointer(mask), c_void_p)
        return cond

    def add_block(self, path: str) -> str | None:
        """给这个程序加持久的阻止过滤器（已有则不动）；返回它的程序标识，文件不存在返回 None。"""
        blob = self._app_blob(path)
        if not blob:
            return None
        try:
            app = bytes(blob.contents.data[:blob.contents.size]).decode("utf-16-le").rstrip("\x00")
            for layer in LAYERS:
                self._add(layer, [self._app_condition(blob)], FWP_ACTION_BLOCK, WEIGHT_BLOCK,
                          describe("block", app, path), block_key(layer, app), persistent=True)
            return app
        finally:
            self._api.FwpmFreeMemory0(byref(blob))

    def add_permits(self, path: str, fake: ipaddress.IPv4Network) -> list[int]:
        """放行本机和 fake-ip 段；只能在动态会话里加，返回过滤器编号。"""
        if not self.dynamic:
            raise ValueError("放行过滤器必须加在动态会话里，后台程序退出时才会自动消失")
        blob = self._app_blob(path)
        if not blob:
            return []
        try:
            app = bytes(blob.contents.data[:blob.contents.size]).decode("utf-16-le").rstrip("\x00")
            ids = []
            for kind, layer, net in permit_networks(fake):
                conditions = [self._app_condition(blob), self._address_condition(net)]
                new_id = self._add(layer, conditions, FWP_ACTION_PERMIT, WEIGHT_PERMIT,
                                   describe(kind, app, path), None, persistent=False)
                if new_id is not None:
                    ids.append(new_id)
            return ids
        finally:
            self._keep.clear()
            self._api.FwpmFreeMemory0(byref(blob))

    def delete_ids(self, ids: list[int]) -> None:
        for filter_id in ids:
            self._check(self._api.FwpmFilterDeleteById0(self._handle, c_uint64(filter_id)), "删除过滤器",
                        tuple(NOT_FOUND_CODES))

    # -------------------------------------------------------------- 列出和清理

    def _all_filters(self) -> Iterator[FILTER]:
        enum = c_void_p()
        self._check(self._api.FwpmFilterCreateEnumHandle0(self._handle, None, byref(enum)), "列出过滤器")
        try:
            while True:
                entries, count = POINTER(POINTER(FILTER))(), c_uint32()
                self._check(self._api.FwpmFilterEnum0(self._handle, enum, ENUM_BATCH, byref(entries), byref(count)),
                            "列出过滤器")
                try:
                    for i in range(count.value):
                        yield entries[i].contents
                finally:
                    if count.value:
                        self._api.FwpmFreeMemory0(byref(entries))
                if count.value < ENUM_BATCH:
                    return
        finally:
            self._api.FwpmFilterDestroyEnumHandle0(self._handle, enum)

    def list_ours(self) -> list[Ours]:
        """闸门子层里现有的过滤器（包括别的会话加的动态过滤器）。"""
        ours = []
        for flt in self._all_filters():
            if flt.subLayerKey.uuid() != SUBLAYER_KEY:
                continue
            parsed = parse_description(flt.displayData.description) or ("unknown", "", "")
            ours.append(Ours(flt.filterId, parsed[0], parsed[1], parsed[2], bool(flt.flags & FLAG_PERSISTENT)))
        return ours

    def remove_app(self, app: str) -> None:
        """删掉某个程序的阻止过滤器（它已经不在了）。放行过滤器归后台程序的动态会话管。"""
        self.delete_ids([o.id for o in self.list_ours() if o.persistent and o.app.lower() == app.lower()])

    def delete_all(self) -> None:
        """卸载：删掉闸门的全部过滤器、子层和提供者。"""
        self.delete_ids([o.id for o in self.list_ours()])
        self._check(self._api.FwpmSubLayerDeleteByKey0(self._handle, byref(GUID.of(SUBLAYER_KEY))), "删除子层",
                    tuple(NOT_FOUND_CODES))
        self._check(self._api.FwpmProviderDeleteByKey0(self._handle, byref(GUID.of(PROVIDER_KEY))), "删除提供者",
                    tuple(NOT_FOUND_CODES))


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False
