"""
Registrazione automatica sul broker MQTT (certificato client senza configurazione).

1. Al primo contatto la CA del broker viene chiesta a https://host/ca.crt (porta 443),
   verificando il certificato pubblico del dominio (es. Let's Encrypt). Se il broker
   non lo pubblica (rete locale, indirizzo IP) viene scaricata dal servizio di
   registrazione senza verificarla (fiducia al primo contatto). Poi serve a
   verificare il servizio stesso e la connessione MQTT.
2. La chiave privata (EC P-256) viene generata qui e non lascia mai l'in-out:
   al broker arriva solo una richiesta CSR con CN = client ID.
3. Il broker firma subito la richiesta e ritorna il certificato.
4. Il rinnovo usa la stessa chiave: il broker riconosce la chiave del certificato
   attuale e rilascia il nuovo senza bisogno di altro.
5. Se la connessione MQTT viene rifiutata, la CRL del broker dice se il certificato
   è stato revocato (nuova registrazione) o sospeso (canale chiuso: si aspetta).
6. Se il broker ha una CA diversa da quella salvata (es. reinstallato senza backup),
   la nuova viene accettata solo con una prova: il segreto ricevuto dal broker quando
   era ancora riconosciuto (vale anche con un indirizzo IP), oppure https://host/ca.crt
   con certificato pubblico valido per il dominio. Mai senza verifica, altrimenti chiunque si mettesse al
   posto del broker potrebbe ricevere le pesate e usare l'accesso remoto.
"""
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import ssl
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Optional

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.x509.oid import NameOID

TIMEOUT = 20
# Il certificato viene rinnovato quando mancano meno di questi giorni alla scadenza
RENEW_BEFORE_DAYS = 60


class EnrollmentError(Exception):
	def __init__(self, message: str, code: str = ""):
		super().__init__(message)
		self.code = code


def _write_atomic(path: str, data: bytes, mode: int = 0o644) -> None:
	directory = os.path.dirname(path)
	try:
		os.makedirs(directory, exist_ok=True)
		fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-")
	except OSError as e:
		raise EnrollmentError(f"Impossibile scrivere nella cartella dei certificati {directory}: {e}", "file_access")
	try:
		with os.fdopen(fd, "wb") as f:
			f.write(data)
		os.chmod(tmp, mode)
		os.replace(tmp, path)
	except BaseException:
		try:
			os.remove(tmp)
		except OSError:
			pass
		raise


def load_certificate(path: str) -> Optional[x509.Certificate]:
	try:
		with open(path, "rb") as f:
			return x509.load_pem_x509_certificate(f.read())
	except (OSError, ValueError):
		return None


def needs_renewal(cert_path: str) -> bool:
	cert = load_certificate(cert_path)
	if cert is None:
		return True
	return cert.not_valid_after_utc < datetime.now(timezone.utc) + timedelta(days=RENEW_BEFORE_DAYS)


def _load_or_create_key(key_path: str):
	"""Carica la chiave privata; la crea solo se il file non esiste. Una chiave esistente
	ma illeggibile non viene mai sostituita: il broker la conosce già."""
	try:
		with open(key_path, "rb") as f:
			data = f.read()
	except FileNotFoundError:
		data = None
	except OSError as e:
		raise EnrollmentError(f"Chiave privata {key_path} non leggibile: {e}", "key_access")
	if data is not None:
		try:
			return serialization.load_pem_private_key(data, password=None)
		except ValueError as e:
			raise EnrollmentError(f"Chiave privata {key_path} non valida: {e}", "key_invalid")
	key = ec.generate_private_key(ec.SECP256R1())
	pem = key.private_bytes(
		serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
	)
	_write_atomic(key_path, pem, 0o600)
	return key


def _public_der(public_key) -> bytes:
	return public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


# ALPN della registrazione: sulla porta unica del broker (443) smista la connessione
# verso il servizio di registrazione. Sulla porta dedicata (8884) viene ignorato.
ALPN_ENROLL = "baronpesi-enroll"
# Porta HTTPS con il certificato pubblico del dominio (pannello del broker)
PUBLIC_PORT = 443


def _request(host: str, port: int, method: str, path: str, ctx: ssl.SSLContext, body: Optional[dict] = None,
			 alpn: str = ALPN_ENROLL):
	ctx.set_alpn_protocols([alpn])
	conn = http.client.HTTPSConnection(host, port, timeout=TIMEOUT, context=ctx)
	try:
		headers = {"Accept": "application/json"}
		data = None
		if body is not None:
			data = json.dumps(body).encode()
			headers["Content-Type"] = "application/json"
		conn.request(method, path, body=data, headers=headers)
		resp = conn.getresponse()
		return resp.status, resp.read()
	except ssl.SSLCertVerificationError as e:
		# 62/64: la catena è valida ma il certificato è per un altro nome o indirizzo
		code = "tls_host" if e.verify_code in (62, 64) else "tls"
		raise EnrollmentError(
			f"Il certificato del broker non è valido per '{host}' ({e.verify_message}). "
			"L'host deve coincidere con BROKER_HOST del broker",
			code,
		)
	except (OSError, http.client.HTTPException) as e:
		raise EnrollmentError(f"Servizio {host}:{port} non raggiungibile: {e}", "network")
	finally:
		conn.close()


def _parse_ca(data: bytes) -> x509.Certificate:
	try:
		ca = x509.load_pem_x509_certificate(data)
		if not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
			raise ValueError("non è una CA")
	except (ValueError, x509.ExtensionNotFound) as e:
		raise EnrollmentError(f"La CA ricevuta dal broker non è valida: {e}", "ca")
	return ca


def _is_ip(host: str) -> bool:
	try:
		ipaddress.ip_address(host.strip("[]"))
		return True
	except ValueError:
		return False


def fetch_public_ca(host: str) -> x509.Certificate:
	"""CA del broker da https://host/ca.crt, verificando il certificato pubblico del dominio."""
	if _is_ip(host):
		raise EnrollmentError("il broker è configurato con un indirizzo IP e non con un nome di dominio", "public_ca")
	ctx = ssl.create_default_context()
	ctx.load_verify_locations(certifi.where())
	status, data = _request(host, PUBLIC_PORT, "GET", "/ca.crt", ctx, alpn="http/1.1")
	if status != 200:
		raise EnrollmentError(f"https://{host}/ca.crt non disponibile (HTTP {status})", "public_ca")
	return _parse_ca(data)


def _fingerprint(ca: x509.Certificate) -> str:
	return ca.fingerprint(hashes.SHA256()).hex()


def refresh_recovery_secret(host: str, port: int, client_id: str, ca_path: str, key_path: str, secret_path: str) -> bool:
	"""Riceve dal broker (verificato con la CA salvata) il segreto con cui riconoscerlo se cambia
	la CA. Ritorna True se è nuovo, False se è già salvato o il broker non lo prevede."""
	ca = load_certificate(ca_path)
	if ca is None:
		return False
	key = _load_or_create_key(key_path)
	message = f"baronpesi-secret|{client_id}|{_fingerprint(ca)}".encode()
	if isinstance(key, ec.EllipticCurvePrivateKey):
		signature = key.sign(message, ec.ECDSA(hashes.SHA256()))
	else:
		signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
	ctx = ssl.create_default_context(cadata=ca.public_bytes(serialization.Encoding.PEM).decode())
	status, data = _request(host, port, "POST", "/recovery/secret", ctx, {
		"client_id": client_id, "signature": base64.b64encode(signature).decode(),
	})
	if status != 200:
		return False
	try:
		secret = json.loads(data)["secret"]
		if len(secret) < 32:
			raise ValueError
	except (ValueError, KeyError, TypeError):
		raise EnrollmentError("Segreto di recupero ricevuto dal broker non valido", "recovery")
	if _read_secret(secret_path) == secret:
		return False
	_write_atomic(secret_path, secret.encode(), 0o600)
	return True


def _read_secret(path: str) -> Optional[str]:
	try:
		with open(path, "r", encoding="utf-8") as f:
			return f.read().strip() or None
	except (OSError, ValueError):
		return None


def fetch_proven_ca(host: str, port: int, client_id: str, secret: str) -> x509.Certificate:
	"""CA attuale del broker, accettata solo se il broker dimostra di conoscere il segreto di questo in-out."""
	ctx = ssl.create_default_context()
	ctx.check_hostname = False
	ctx.verify_mode = ssl.CERT_NONE  # la CA non è ancora nota: la verifica è la prova qui sotto
	nonce = secrets.token_hex(32)
	status, data = _request(host, port, "POST", "/recovery/ca", ctx, {"client_id": client_id, "nonce": nonce})
	if status != 200:
		raise EnrollmentError(f"il broker non fornisce la prova di recupero (HTTP {status}): controlla RECOVERY_KEY", "recovery")
	try:
		payload = json.loads(data)
		ca = _parse_ca(payload["ca"].encode())
		proof = payload["proof"].encode()
	except (ValueError, KeyError, TypeError, AttributeError):
		raise EnrollmentError("prova di recupero non valida", "recovery")
	message = f"baronpesi-ca|{client_id}|{nonce}|{_fingerprint(ca)}".encode()
	if not hmac.compare_digest(proof, hmac.new(secret.encode(), message, hashlib.sha256).hexdigest().encode()):
		raise EnrollmentError("il broker non ha dimostrato di essere quello conosciuto (RECOVERY_KEY diversa?)", "recovery")
	return ca


def replaced_ca(host: str, port: int, client_id: str, ca_path: str, secret_path: str) -> Optional[x509.Certificate]:
	"""Nuova CA del broker, verificata con il segreto di recupero o tramite il dominio. None se è quella già salvata."""
	secret = _read_secret(secret_path)
	problem = "nessun segreto di recupero ricevuto prima del cambio"
	new = None
	if secret:
		try:
			new = fetch_proven_ca(host, port, client_id, secret)
		except EnrollmentError as e:
			problem = str(e)
	if new is None:
		try:
			new = fetch_public_ca(host)
		except EnrollmentError as e:
			raise EnrollmentError(f"{problem}; {e}", e.code)
	old = load_certificate(ca_path)
	return None if old is not None and old == new else new


def install_ca(ca: x509.Certificate, ca_path: str, cert_path: str) -> None:
	"""Sostituisce la CA salvata. Prima si toglie il certificato client, firmato dalla vecchia:
	se ci si interrompe a metà, al giro successivo si riparte da qui."""
	try:
		os.remove(cert_path)
	except FileNotFoundError:
		pass
	except OSError as e:
		raise EnrollmentError(f"Impossibile eliminare {cert_path}: {e}", "file_access")
	_write_atomic(ca_path, ca.public_bytes(serialization.Encoding.PEM))


def _fetch_ca(host: str, port: int) -> x509.Certificate:
	"""Primo contatto: CA verificata tramite il dominio o, se non è pubblicata, senza
	verifica dal servizio di registrazione (fiducia al primo contatto)."""
	try:
		return fetch_public_ca(host)
	except EnrollmentError:
		pass
	ctx = ssl.create_default_context()
	ctx.check_hostname = False
	ctx.verify_mode = ssl.CERT_NONE
	status, data = _request(host, port, "GET", "/ca.crt", ctx)
	if status != 200:
		raise EnrollmentError(f"Download della CA dal broker fallito (HTTP {status})", "ca")
	return _parse_ca(data)


# Stato del certificato client secondo la CRL del broker
STATUS_VALID = "valid"
STATUS_REVOKED = "revoked"   # revocato (es. dispositivo eliminato): serve una nuova registrazione
STATUS_HOLD = "hold"         # sospeso: canale chiuso sul broker, bisogna aspettare che venga riaperto


def certificate_status(host: str, port: int, ca_path: str, cert_path: str) -> Optional[str]:
	"""
	Controlla sulla CRL del broker (verificata con la CA salvata) se il certificato
	client è valido, revocato o sospeso. Ritorna None se non è possibile saperlo
	(certificato o CA mancanti, broker senza CRL pubblicata).
	"""
	ca = load_certificate(ca_path)
	cert = load_certificate(cert_path)
	if ca is None or cert is None:
		return None
	try:
		cert.verify_directly_issued_by(ca)
	except Exception:
		return STATUS_REVOKED  # rilasciato da un'altra CA: il broker non lo accetterà mai
	ctx = ssl.create_default_context(cadata=ca.public_bytes(serialization.Encoding.PEM).decode())
	status, data = _request(host, port, "GET", "/crl.pem", ctx)
	if status != 200:
		return None
	try:
		crl = x509.load_pem_x509_crl(data)
	except ValueError:
		return None
	if not crl.is_signature_valid(ca.public_key()):
		raise EnrollmentError("La CRL ricevuta non è firmata dalla CA del broker", "crl")
	revoked = crl.get_revoked_certificate_by_serial_number(cert.serial_number)
	if revoked is None:
		return STATUS_VALID
	try:
		reason = revoked.extensions.get_extension_for_class(x509.CRLReason).value.reason
	except x509.ExtensionNotFound:
		reason = None
	return STATUS_HOLD if reason == x509.ReasonFlags.certificate_hold else STATUS_REVOKED


def enroll(host: str, port: int, client_id: str, ca_path: str, cert_path: str, key_path: str, hostname: str = "",
		   rotate_key: bool = False) -> x509.Certificate:
	"""
	Ottiene (o rinnova) il certificato client. Ritorna il certificato installato.

	Con `rotate_key` (nuovo certificato richiesto dal broker, o chiave revocata) viene
	generata una chiave nuova, salvata prima in `<key>.new` e messa al posto di quella
	attuale solo dopo aver ricevuto il certificato: se la risposta va persa, il
	tentativo successivo riusa la stessa chiave nuova e il broker la riconosce.
	"""
	pending_key_path = key_path + ".new"
	ca_pem = None
	ca = load_certificate(ca_path)
	if ca is None:
		ca = _fetch_ca(host, port)
		ca_pem = ca.public_bytes(serialization.Encoding.PEM)

	# Da qui in poi il servizio viene verificato con la CA (salvata o appena ricevuta)
	ctx = ssl.create_default_context(cadata=ca.public_bytes(serialization.Encoding.PEM).decode())

	for attempt in range(2):
		use_pending = rotate_key or os.path.exists(pending_key_path)
		key = _load_or_create_key(pending_key_path if use_pending else key_path)
		csr = (
			x509.CertificateSigningRequestBuilder()
			.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, client_id)]))
			.sign(key, hashes.SHA256())
		)
		body = {
			"client_id": client_id,
			"csr": csr.public_bytes(serialization.Encoding.PEM).decode(),
			"hostname": hostname,
		}
		status, data = _request(host, port, "POST", "/enroll", ctx, body)
		try:
			payload = json.loads(data or b"{}")
		except ValueError:
			payload = {}
		if status == 200:
			break
		code = payload.get("code", "")
		detail = payload.get("detail") or f"HTTP {status}"
		if code == "key_revoked" and attempt == 0:
			# La chiave è stata revocata dal broker: se ne genera una nuova
			if use_pending:
				os.remove(pending_key_path)
			rotate_key = True
			continue
		raise EnrollmentError(f"Registrazione rifiutata dal broker: {detail}", code)

	try:
		cert = x509.load_pem_x509_certificate(payload["certificate"].encode())
		cert.verify_directly_issued_by(ca)
	except Exception as e:
		raise EnrollmentError(f"Certificato ricevuto dal broker non valido: {e}", "certificate")
	if _public_der(cert.public_key()) != _public_der(key.public_key()):
		raise EnrollmentError("Il certificato ricevuto non corrisponde alla chiave dell'in-out", "certificate")

	if ca_pem is not None:
		_write_atomic(ca_path, ca_pem)
	if use_pending:
		os.replace(pending_key_path, key_path)
	_write_atomic(cert_path, cert.public_bytes(serialization.Encoding.PEM))
	return cert
