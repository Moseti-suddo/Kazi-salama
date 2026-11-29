"""Fetch a job advert from a user-supplied URL, guarded against SSRF.

The server fetches addresses that users type in, so an attacker could point
it at internal services (localhost, the router, cloud metadata at
169.254.169.254). Every address is resolved first, every resolved IP must be
public, and the connection goes to that checked IP, so a second DNS lookup
cannot swap in a private address (DNS rebinding).
"""
import http.client
import ipaddress
import socket
import ssl
import time
from email.message import Message
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

ALLOWED_SCHEMES = {"http": 80, "https": 443}
TIMEOUT = 10  # seconds per network operation
TOTAL_TIME = 20  # seconds for the whole fetch, redirects included
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
MIN_TEXT = 200  # fewer characters usually means a login wall or a JavaScript-only page
MAX_TEXT = 20_000
USER_AGENT = "KaziSalama/0.1 (job advert screening)"
REDIRECT_CODES = {301, 302, 303, 307, 308}


class FetchError(Exception):
    """The page could not be fetched safely. The message is shown to the user."""


def fetch_advert_text(url):
    deadline = time.monotonic() + TOTAL_TIME
    for _ in range(MAX_REDIRECTS + 1):
        if time.monotonic() > deadline:
            raise FetchError("The site took too long to answer.")
        scheme, host, port, target = _check_url(url)
        ip = _resolve(host, port)
        status, location, content_type, body = _request(scheme, host, ip, port, target, deadline)
        if status in REDIRECT_CODES:
            if not location:
                raise FetchError("The page redirected without saying where to.")
            url = urljoin(url, location)
            continue
        if status != 200:
            raise FetchError(f"The site answered with status {status}.")
        return _page_text(body, content_type)
    raise FetchError("The page redirected too many times.")


def _check_url(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FetchError("That address is not valid.")
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise FetchError("Only http and https addresses can be fetched.")
    if not parts.hostname:
        raise FetchError("That address has no host name.")
    if parts.username or parts.password:
        raise FetchError("Addresses containing a user name or password are not fetched.")
    default_port = ALLOWED_SCHEMES[scheme]
    if port not in (None, default_port):
        raise FetchError("Only the standard web ports (80 and 443) are allowed.")
    host = parts.hostname
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise FetchError("That address is not valid.")
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return scheme, host, default_port, quote(target, safe="/%?=&:@!$'()*+,;")


def _resolve(host, port):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise FetchError("That site could not be found.")
    if not infos:
        raise FetchError("That site could not be found.")
    for info in infos:
        if not _is_public(info[4][0]):
            raise FetchError(
                "That address points to a private or internal network, so it was not fetched."
            )
    return infos[0][4][0]


def _is_public(ip):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped  # ::ffff:127.0.0.1 is really 127.0.0.1
    return addr.is_global and not addr.is_multicast


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Sends the real host name in the Host header but connects to the checked IP."""

    def __init__(self, host, ip, port, timeout):
        super().__init__(host, port=port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to the checked IP; the certificate is still verified against the host name."""

    def __init__(self, host, ip, port, timeout):
        super().__init__(host, port=port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _request(scheme, host, ip, port, target, deadline):
    connection_class = _PinnedHTTPSConnection if scheme == "https" else _PinnedHTTPConnection
    conn = connection_class(host, ip, port, TIMEOUT)
    try:
        conn.request(
            "GET", target, headers={"User-Agent": USER_AGENT, "Accept": "text/html, text/plain"}
        )
        response = conn.getresponse()
        body = _read_limited(response, deadline) if response.status == 200 else b""
        return (
            response.status,
            response.getheader("Location"),
            response.getheader("Content-Type", ""),
            body,
        )
    except (OSError, http.client.HTTPException) as exc:  # covers timeouts and SSL errors
        raise FetchError("The site could not be reached or did not answer in time.") from exc
    finally:
        conn.close()


def _read_limited(response, deadline):
    length = response.getheader("Content-Length")
    if length and length.isdigit() and int(length) > MAX_BYTES:
        raise FetchError("The page is too large to screen.")
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise FetchError("The site took too long to send the page.")
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise FetchError("The page is too large to screen.")
        chunks.append(chunk)
    return b"".join(chunks)


def _page_text(body, content_type):
    if not content_type:
        raise FetchError("The address did not return a web page.")
    header = Message()
    header["Content-Type"] = content_type
    mime = header.get_content_type()
    if mime not in ("text/html", "application/xhtml+xml", "text/plain"):
        raise FetchError("The address did not return a web page.")
    charset = header.get_content_charset() or "utf-8"
    try:
        decoded = body.decode(charset, errors="replace")
    except LookupError:
        decoded = body.decode("utf-8", errors="replace")
    text = decoded.strip() if mime == "text/plain" else _html_to_text(decoded)
    if len(text) < MIN_TEXT:
        raise FetchError(
            "Too little text was found on that page (it may need a login or JavaScript)."
        )
    return text[:MAX_TEXT]


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg"}
    BLOCK = {
        "p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article",
        "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            if self.skip_depth:
                self.skip_depth -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def _html_to_text(html):
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)