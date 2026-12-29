import zlib

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders

# Sotto questa dimensione comprimere non conviene
MIN_SIZE = 500
# Blocchi più grandi si comprimono in un thread: il loop resta libero per i websocket dei pesi
THREAD_SIZE = 64 * 1024
LEVEL = 5
# Solo contenuti che si riducono: immagini, PDF, zip ed Excel sono già compressi
COMPRESSIBLE_TYPES = ("text/", "application/json", "application/javascript", "application/xml", "image/svg+xml")


def _accepts_gzip(value: str) -> bool:
	for item in value.lower().split(","):
		name, _, params = item.partition(";")
		if name.strip() == "gzip":
			return params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
	return False


def _compressible(message) -> bool:
	headers = Headers(raw=message["headers"])
	content_type = headers.get("content-type", "").lower()
	length = headers.get("content-length", "")
	return (
		message["status"] not in (204, 206, 304)  # 206: una parte di file va inviata com'è
		and "content-encoding" not in headers
		and content_type.startswith(COMPRESSIBLE_TYPES)
		and not content_type.startswith("text/event-stream")
		and not (length.isdigit() and int(length) < MIN_SIZE)
	)


class CompressionMiddleware:
	"""Comprime con gzip pagine, script e risposte JSON per i client che lo accettano (tutti i browser).

	Chi non invia `Accept-Encoding: gzip` riceve le risposte come prima. I websocket non sono toccati."""

	def __init__(self, app):
		self.app = app

	async def __call__(self, scope, receive, send):
		if (
			scope["type"] != "http" or scope["method"] == "HEAD"
			or not _accepts_gzip(Headers(scope=scope).get("accept-encoding", ""))
		):
			await self.app(scope, receive, send)
			return

		gzip = None

		def compress(body: bytes, last: bool) -> bytes:
			data = gzip.compress(body)
			return data + gzip.flush() if last else data

		async def send_compressed(message):
			nonlocal gzip
			if message["type"] == "http.response.start":
				if _compressible(message):
					gzip = zlib.compressobj(LEVEL, zlib.DEFLATED, 16 + zlib.MAX_WBITS)  # 16: formato gzip
					headers = MutableHeaders(raw=list(message["headers"]))
					headers["Content-Encoding"] = "gzip"
					headers.add_vary_header("Accept-Encoding")
					del headers["Content-Length"]
					message = {**message, "headers": headers.raw}
			elif message["type"] == "http.response.body" and gzip is not None:
				body, last = message.get("body", b""), not message.get("more_body", False)
				if len(body) > THREAD_SIZE:
					body = await run_in_threadpool(compress, body, last)
				else:
					body = compress(body, last)
				message = {**message, "body": body}
			await send(message)

		await self.app(scope, receive, send_compressed)
