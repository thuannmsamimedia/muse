"""Pure-Python zero-dependency Protobuf wire codec for Meta Muse `hatch.noise` (`hatch.proto`).

Eliminates external `google.protobuf` C-extension version lock issues in frozen PyInstaller `.exe`
builds while maintaining 100% bit-exact wire compatibility with `wss://hatch.metaaivm.com/v1/noise`.
"""
from __future__ import annotations

from dataclasses import dataclass, field

SERVICE_DAEMON = 0
SERVICE_SENTINEL = 1
SERVICE_VAULT = 2
SERVICE_AUTHD = 3
SERVICE_SSH_ACCESS = 4
SERVICE_YOLK = 5


def _encode_varint(value: int) -> bytes:
    if value < 0:
        # Protobuf encodes negative int32/int64 as 64-bit two's-complement unsigned varint (10 bytes)
        value &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value & 0x7F)
    return bytes(out)


def _decode_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift >= 70:
            raise ValueError("Malformed protobuf varint (>10 bytes)")
    raise ValueError("Truncated protobuf varint")


def _to_signed_int64(u: int) -> int:
    u &= 0xFFFFFFFFFFFFFFFF
    return u - 0x10000000000000000 if (u & 0x8000000000000000) else u


def _to_signed_int32(u: int) -> int:
    u &= 0xFFFFFFFF
    return u - 0x100000000 if (u & 0x80000000) else u


def _tag_varint(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _tag_bytes(field_no: int, payload: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(payload)) + payload


def _iter_fields(buf: bytes):
    pos = 0
    end = len(buf)
    while pos < end:
        key, pos = _decode_varint(buf, pos)
        field_no = key >> 3
        wire_type = key & 0x07
        if wire_type == 0:
            val, pos = _decode_varint(buf, pos)
            yield field_no, wire_type, val
        elif wire_type == 1:
            if pos + 8 > end:
                raise ValueError("Truncated fixed64 field")
            yield field_no, wire_type, buf[pos : pos + 8]
            pos += 8
        elif wire_type == 2:
            length, pos = _decode_varint(buf, pos)
            if pos + length > end:
                raise ValueError("Truncated length-delimited field")
            yield field_no, wire_type, buf[pos : pos + length]
            pos += length
        elif wire_type == 5:
            if pos + 4 > end:
                raise ValueError("Truncated fixed32 field")
            yield field_no, wire_type, buf[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire_type={wire_type}")


@dataclass
class NoiseTransportFrame:
    chunk_id: int | None = None
    chunk_index: int | None = None
    total_chunks: int | None = None
    payload: bytes | None = None

    def SerializeToString(self) -> bytes:
        # All 4 fields are `optional` in hatch.proto -> explicit presence even when 0 or b""
        parts: list[bytes] = []
        if self.chunk_id is not None:
            parts.append(_tag_varint(1, self.chunk_id))
        if self.chunk_index is not None:
            parts.append(_tag_varint(2, self.chunk_index & 0xFFFFFFFF))
        if self.total_chunks is not None:
            parts.append(_tag_varint(3, self.total_chunks & 0xFFFFFFFF))
        if self.payload is not None:
            parts.append(_tag_bytes(4, self.payload))
        return b"".join(parts)

    @classmethod
    def FromString(cls, raw: bytes) -> NoiseTransportFrame:
        cid: int | None = None
        cidx: int | None = None
        tot: int | None = None
        pay: bytes | None = None
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 0:
                cid = _to_signed_int64(val)
            elif fno == 2 and wtype == 0:
                cidx = int(val) & 0xFFFFFFFF
            elif fno == 3 and wtype == 0:
                tot = int(val) & 0xFFFFFFFF
            elif fno == 4 and wtype == 2:
                pay = bytes(val)
        return cls(
            chunk_id=0 if cid is None else cid,
            chunk_index=0 if cidx is None else cidx,
            total_chunks=0 if tot is None else tot,
            payload=b"" if pay is None else pay,
        )


@dataclass
class Header:
    key: str = ""
    value: str = ""

    def SerializeToString(self) -> bytes:
        parts: list[bytes] = []
        if self.key:
            parts.append(_tag_bytes(1, self.key.encode("utf-8")))
        if self.value:
            parts.append(_tag_bytes(2, self.value.encode("utf-8")))
        return b"".join(parts)

    @classmethod
    def FromString(cls, raw: bytes) -> Header:
        k = ""
        v = ""
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 2:
                k = bytes(val).decode("utf-8", errors="replace")
            elif fno == 2 and wtype == 2:
                v = bytes(val).decode("utf-8", errors="replace")
        return cls(key=k, value=v)


@dataclass
class ApplicationRequest:
    verb: str = ""
    path: str = ""
    headers: list[Header] = field(default_factory=list)
    body: bytes = b""
    end_body: bool = False

    def SerializeToString(self) -> bytes:
        parts: list[bytes] = []
        if self.verb:
            parts.append(_tag_bytes(1, self.verb.encode("utf-8")))
        if self.path:
            parts.append(_tag_bytes(2, self.path.encode("utf-8")))
        for h in self.headers:
            parts.append(_tag_bytes(3, h.SerializeToString()))
        if self.body:
            parts.append(_tag_bytes(4, self.body))
        if self.end_body:
            parts.append(_tag_varint(5, 1))
        return b"".join(parts)

    @classmethod
    def FromString(cls, raw: bytes) -> ApplicationRequest:
        verb = ""
        path = ""
        hdrs: list[Header] = []
        body = b""
        end_body = False
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 2:
                verb = bytes(val).decode("utf-8", errors="replace")
            elif fno == 2 and wtype == 2:
                path = bytes(val).decode("utf-8", errors="replace")
            elif fno == 3 and wtype == 2:
                hdrs.append(Header.FromString(bytes(val)))
            elif fno == 4 and wtype == 2:
                body = bytes(val)
            elif fno == 5 and wtype == 0:
                end_body = bool(val)
        return cls(verb=verb, path=path, headers=hdrs, body=body, end_body=end_body)


@dataclass
class ApplicationResponse:
    status: int = 0
    headers: list[Header] = field(default_factory=list)
    body: bytes = b""
    end_body: bool = False

    @classmethod
    def FromString(cls, raw: bytes) -> ApplicationResponse:
        status = 0
        hdrs: list[Header] = []
        body = b""
        end_body = False
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 0:
                status = _to_signed_int32(val)
            elif fno == 2 and wtype == 2:
                hdrs.append(Header.FromString(bytes(val)))
            elif fno == 3 and wtype == 2:
                body = bytes(val)
            elif fno == 4 and wtype == 0:
                end_body = bool(val)
        return cls(status=status, headers=hdrs, body=body, end_body=end_body)


@dataclass
class BodyChunk:
    data: bytes = b""
    end_body: bool = False

    @classmethod
    def FromString(cls, raw: bytes) -> BodyChunk:
        data = b""
        end_body = False
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 2:
                data = bytes(val)
            elif fno == 2 and wtype == 0:
                end_body = bool(val)
        return cls(data=data, end_body=end_body)


@dataclass
class Reset:
    code: int = 0
    reason: str = ""

    @classmethod
    def FromString(cls, raw: bytes) -> Reset:
        code = 0
        reason = ""
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 0:
                code = _to_signed_int32(val)
            elif fno == 2 and wtype == 2:
                reason = bytes(val).decode("utf-8", errors="replace")
        return cls(code=code, reason=reason)


@dataclass
class ServiceFrame:
    stream_id: int = 0
    request: ApplicationRequest | None = None
    response: ApplicationResponse | None = None
    body_chunk: BodyChunk | None = None
    reset: Reset | None = None

    def WhichOneof(self, name: str) -> str | None:
        if name != "kind":
            raise ValueError(f"Unknown oneof {name!r}")
        if self.request is not None:
            return "request"
        if self.response is not None:
            return "response"
        if self.body_chunk is not None:
            return "body_chunk"
        if self.reset is not None:
            return "reset"
        return None

    def SerializeToString(self) -> bytes:
        parts: list[bytes] = []
        if self.stream_id:
            parts.append(_tag_varint(1, self.stream_id))
        if self.request is not None:
            parts.append(_tag_bytes(2, self.request.SerializeToString()))
        return b"".join(parts)

    @classmethod
    def FromString(cls, raw: bytes) -> ServiceFrame:
        sid = 0
        req: ApplicationRequest | None = None
        resp: ApplicationResponse | None = None
        bchunk: BodyChunk | None = None
        rst: Reset | None = None
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 0:
                sid = _to_signed_int64(val)
            elif fno == 2 and wtype == 2:
                req = ApplicationRequest.FromString(bytes(val))
                resp = bchunk = rst = None
            elif fno == 3 and wtype == 2:
                resp = ApplicationResponse.FromString(bytes(val))
                req = bchunk = rst = None
            elif fno == 4 and wtype == 2:
                bchunk = BodyChunk.FromString(bytes(val))
                req = resp = rst = None
            elif fno == 5 and wtype == 2:
                rst = Reset.FromString(bytes(val))
                req = resp = bchunk = None
        return cls(stream_id=sid, request=req, response=resp, body_chunk=bchunk, reset=rst)


@dataclass
class ServiceRequest:
    service: int = SERVICE_DAEMON
    payload: bytes = b""

    def SerializeToString(self) -> bytes:
        parts: list[bytes] = []
        if self.service:
            parts.append(_tag_varint(1, self.service))
        if self.payload:
            parts.append(_tag_bytes(2, self.payload))
        return b"".join(parts)


@dataclass
class ServiceResponse:
    payload: bytes = b""

    @classmethod
    def FromString(cls, raw: bytes) -> ServiceResponse:
        payload = b""
        for fno, wtype, val in _iter_fields(raw):
            if fno == 1 and wtype == 2:
                payload = bytes(val)
        return cls(payload=payload)
