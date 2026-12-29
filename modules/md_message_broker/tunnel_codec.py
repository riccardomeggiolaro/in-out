"""Formato compatto dei messaggi del tunnel MQTT.

Il codice usa intestazioni e messaggi con i nomi lunghi: qui si accorciano appena prima
dell'invio e si ripristinano appena ricevuti, così pagine e API non cambiano.

- intestazione: chiavi e tipi di una lettera ({"t":"ws_msg","id":...,"bin":false} -> {"t":"w","i":...});
- messaggi websocket di peso e diagnostica: chiavi corte (tipo "k"), solo se il messaggio
  si ricostruisce identico byte per byte, altrimenti passa com'è;
- messaggi grandi (pagine, API, websocket): compressi per intero con zlib. Un messaggio
  compresso inizia per "x", uno normale per "{".

ATTENZIONE: questo file esiste sia nel broker (app/tunnel_codec.py) sia nell'in-out
(modules/md_message_broker/tunnel_codec.py). Le tabelle devono restare uguali.
"""
import json
import zlib

KEYS = {
	"id": "i", "method": "m", "path": "p", "headers": "h", "status": "s", "error": "e", "ok": "o",
	"subprotocol": "u", "subprotocols": "l", "code": "c", "key": "k", "user": "r", "data": "d",
}
# I messaggi websocket (ws_msg) sono a parte: il tipo dice anche com'è fatto il corpo
KINDS = {
	"http": "h", "info": "i", "ws_open": "o", "ws_close": "c",
	"ssh_open": "O", "ssh_data": "D", "ssh_close": "C",
}
WS_TEXT, WS_BINARY, WS_SHORT = "w", "b", "k"
# Peso in tempo reale e diagnostica della pesa
BODY_KEYS = {
	"status": "s", "type": "t", "net_weight": "n", "gross_weight": "g", "tare": "a", "unite_measure": "u",
	"potential_net_weight": "p", "over_max_theshold": "o", "photocells": "f",
	"firmware": "w", "model_name": "m", "serial_number": "r",
}
_LONG_KEYS = {v: k for k, v in KEYS.items()}
_LONG_KINDS = {v: k for k, v in KINDS.items()}
_LONG_BODY_KEYS = {v: k for k, v in BODY_KEYS.items()}

MAX_SHORT_BODY = 1024        # oltre, conviene la compressione
MIN_COMPRESS = 256
FAST_COMPRESS = 1024 * 1024  # da qui in su si comprime meno, ma in fretta
MAX_MESSAGE = 33 * 1024 * 1024  # corpo di 32 MB più intestazione
MAX_HEADER = 256 * 1024
# Contenuti già compressi: riprovarci costa CPU e non riduce nulla
_COMPRESSED_TYPES = (
	"image/", "video/", "audio/", "font/woff", "application/pdf", "application/zip", "application/gzip",
	"application/vnd.openxmlformats",
)


def _dumps(value) -> bytes:
	# Stessa codifica dei messaggi websocket dell'in-out
	return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _rename(body: bytes, names: dict) -> bytes:
	return _dumps({names.get(k, k): v for k, v in json.loads(body).items()})


def _shorten(body: bytes):
	"""Corpo con le chiavi corte, o None se non è un messaggio che si ricostruisce identico."""
	if len(body) > MAX_SHORT_BODY or not body.startswith(b"{"):
		return None
	try:
		short = _rename(body, BODY_KEYS)
		if len(short) < len(body) and _rename(short, _LONG_BODY_KEYS) == body:
			return short
	except (ValueError, RecursionError):
		pass
	return None


def _compressible(header: dict) -> bool:
	if str(header.get("t")).startswith("ssh_"):
		return False  # byte cifrati
	for name, value in header.get("headers") or []:
		name, value = str(name).lower(), str(value).lower()
		if name == "content-encoding" and value != "identity":
			return False
		if name == "content-type" and value.startswith(_COMPRESSED_TYPES) and "svg" not in value:
			return False
	return True


def encode(header: dict, body: bytes = b"") -> bytes:
	kind = header.get("t")
	head = {KEYS.get(k, k): v for k, v in header.items()}
	if kind == "ws_msg":
		head["t"] = WS_BINARY if head.pop("bin", False) else WS_TEXT
		short = _shorten(body) if head["t"] == WS_TEXT else None
		if short is not None:
			head["t"], body = WS_SHORT, short
	else:
		head["t"] = KINDS.get(kind, kind)
	payload = json.dumps(head, separators=(",", ":"), ensure_ascii=True).encode() + b"\n" + body
	if len(payload) >= MIN_COMPRESS and _compressible(header):
		packed = zlib.compress(payload, 1 if len(payload) > FAST_COMPRESS else 6)
		if len(packed) < len(payload):
			return packed
	return payload


def _unpack(payload: bytes, limit: int):
	"""(dati, True se completi). I messaggi non compressi passano invariati."""
	if payload[:1] != b"x":
		return payload, True
	unpacker = zlib.decompressobj()
	try:
		data = unpacker.decompress(payload, limit)
	except zlib.error as e:
		raise ValueError(f"messaggio compresso non valido: {e}") from e
	return data, unpacker.eof


def _parse_header(head: bytes):
	"""(intestazione con i nomi lunghi, True se il corpo ha le chiavi corte)."""
	short = json.loads(head)
	if not isinstance(short, dict):
		raise ValueError("intestazione non valida")
	header = {_LONG_KEYS.get(k, k): v for k, v in short.items()}
	kind = header.get("t")
	if not isinstance(kind, str):
		raise ValueError("tipo di messaggio non valido")
	if kind in (WS_TEXT, WS_BINARY, WS_SHORT):
		header["t"], header["bin"] = "ws_msg", kind == WS_BINARY
	else:
		header["t"] = _LONG_KINDS.get(kind, kind)
	return header, kind == WS_SHORT


def decode_header(payload: bytes) -> dict:
	"""Solo l'intestazione, senza decomprimere il corpo."""
	data, _ = _unpack(payload, MAX_HEADER)
	return _parse_header(data.partition(b"\n")[0])[0]


def decode(payload: bytes):
	data, complete = _unpack(payload, MAX_MESSAGE)
	if not complete:
		raise ValueError("messaggio compresso troncato o troppo grande")
	head, _, body = data.partition(b"\n")
	header, short = _parse_header(head)
	if short:
		try:
			body = _rename(body, _LONG_BODY_KEYS)
		except AttributeError as e:
			raise ValueError("messaggio websocket non valido") from e
	return header, body
