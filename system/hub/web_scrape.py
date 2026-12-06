# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
Copyright (c) 2026 BACH Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

"""
WebScrapeHandler - Browser-Steuerung (ersetzt Playwright MCP)
==============================================================
bach web-scrape get <url>           HTTP GET, Body zurückgeben
bach web-scrape links <url>         Alle Links einer Seite
bach web-scrape forms <url>         Formular-Felder erkennen
bach web-scrape screenshot <url>    Screenshot (braucht selenium)
bach web-scrape headers <url>       Response-Headers anzeigen

Task: 996
"""
import os
import re
import sys
import socket
import ipaddress
from pathlib import Path
from urllib.parse import urljoin, urlparse
from typing import List, Tuple
from .base import BaseHandler
from .canonical_seam import CanonicalSeam, require_canonical

# --- Provider-Seam: Altpfad oder kanonisches Modul ---------------------------------
# Dieser Handler ist die BACH-eigene Fassung dessen, was das Modul `web-scraper`
# eigenstaendig kann. Gleichheit ist gegen eine echte Seite belegt, und seit
# web-scraper 0.1.1+ laesst sich auch die letzte abweichende Schutzgrenze angleichen
# (`max_redirects`). Deshalb konsumiert BACH jetzt standardmaessig das kanonische
# Modul; der BACH-eigene Pfad bleibt vollwertig waehlbar. Details bei ENGINE_DEFAULT.
# Vertrag wie in ellmos-homebase-mcp/MODE-CONTRACT.md:
#
#     mode = canonical + Ziel nicht erreichbar  =>  klarer Fehler.
#     NIEMALS stiller Wechsel zurueck auf den Altpfad.
#
# Begruendung dort und hier dieselbe: Ein stiller Rueckfall meldet Erfolg, obwohl eine
# andere Implementierung geantwortet hat. Ein leiser Erfolg aus der falschen Quelle ist
# schaedlicher als ein lauter Fehlschlag -- man merkt jahrelang nicht, dass die
# Umstellung nie gegriffen hat.
ENGINE_ENV = "BACH_WEB_SCRAPE_ENGINE"
ENGINE_BUNDLED = "bundled"
ENGINE_CANONICAL = "canonical"
ENGINES = (ENGINE_BUNDLED, ENGINE_CANONICAL)

# Default ist das kanonische Modul. Der Weg dorthin ging ueber zwei Messungen:
# Einheit 4b zeigte Gleichheit im ERFOLGSFALL (get, links, forms, headers liefern
# ueber beide Engines dieselbe normalisierte Ausgabe gegen eine echte Seite), aber
# eine Abweichung in den SCHUTZGRENZEN -- dieser Handler folgt bis zu
# MAX_REDIRECTS=5, das Modul folgte fest 10. Ein Default-Wechsel waere damals eine
# stillschweigende Lockerung einer Sicherheitsgrenze gewesen, und sieben Tests in
# TestWebScrapeSecurity haben das auch prompt gezeigt. Statt die Tests anzupassen
# wurde die Ursache behoben: web-scraper nimmt `max_redirects` seit 0.1.1+ als
# Parameter entgegen (PR #2), die Grenze gehoert damit dem Aufrufer. Unten werden
# alle drei Grenzen -- Timeout, Byte-Limit, Redirects -- explizit mitgegeben; die
# Sicherheitstests laufen unveraendert gruen.
ENGINE_DEFAULT = ENGINE_CANONICAL


class EngineConfigError(RuntimeError):
    """Der konfigurierte Engine-Wert ist unbekannt."""


class CanonicalEngineUnavailable(RuntimeError):
    """`canonical` gewaehlt, aber das kanonische Modul ist nicht erreichbar."""


def resolve_engine(environ=None) -> str:
    """Gewaehlte Engine, fail-closed bei einem unbekannten Wert.

    Ein Tippfehler darf nicht stillschweigend als Altpfad durchgehen -- sonst sieht ein
    beabsichtigtes `canonical` genauso aus wie gar keine Konfiguration.
    """
    source = os.environ if environ is None else environ
    value = (source.get(ENGINE_ENV) or "").strip().lower() or ENGINE_DEFAULT
    if value not in ENGINES:
        raise EngineConfigError(
            f"{ENGINE_ENV}={value!r} ist unbekannt. Erlaubt: "
            + ", ".join(ENGINES)
            + f". Ohne gesetzte Variable gilt {ENGINE_DEFAULT!r}."
        )
    return value


# Die Flaeche, die dieser Seam vom kanonischen Modul verlangt. Sie wird vor jedem
# Zugriff geprueft, nicht nur importiert: der Name `web_scraper` ist auf PyPI von
# einem fremden Paket belegt (Vahid Vaezian 1.0, 2018), und wer das vor 611c1a1 einmal
# installiert hat, traegt es weiter in seiner Umgebung. Begruendung: canonical_seam.py.
# `max_redirects` steht hier nicht zufaellig -- ohne diesen Parameter faellt die
# Redirect-Grenze dieses Handlers still auf die des Moduls zurueck, und genau das war
# der Grund, warum der Default-Wechsel bis zu web-scraper PR #2 blockiert war.
CANONICAL_SEAM = CanonicalSeam(
    module="web_scraper",
    attribute="WebScraper",
    distribution="web-scraper",
    repo_url="github.com/open201miles/web-scraper",
    params=("timeout", "max_bytes", "max_redirects"),
    # Nur `get` und `headers` -- das sind die beiden Operationen, die dieser Seam
    # tatsaechlich aufruft. Das Modul kann mehr (links, forms, screenshot, extract),
    # aber diese Flaeche geht nicht durch `_request()`: der Handler parst Links und
    # Formulare selbst aus dem geholten Body. Eine Pruefung soll den Vertrag abbilden,
    # auf den man sich verlaesst, nicht den vollen Funktionsumfang des Moduls --
    # sonst scheitert sie an legitimen Teil-Implementierungen (auch an den eigenen
    # Test-Doubles) und verliert genau dadurch ihre Glaubwuerdigkeit.
    operations=("get", "headers"),
    env_var=ENGINE_ENV,
    canonical_value=ENGINE_CANONICAL,
    bundled_value=ENGINE_BUNDLED,
    error=CanonicalEngineUnavailable,
)


class CanonicalResponse:
    """Bildet die Rueckgabe von `WebScraper.get()` auf die Flaeche dieses Handlers ab.

    Das Modul liefert ein **dict**, kein Response-Objekt, und benennt die Felder anders:

        Modul (get)          dieser Handler
        -------------------  -----------------
        url                  url
        status               status_code
        body                 text
        content_type         headers["content-type"]
        length               total_length
        truncated            truncated

    `get()` liefert **keine vollstaendigen Header** -- nur den Content-Type. Fuer echte
    Header hat das Modul eine eigene Operation (`WebScraper.headers()`). Solange dieser
    Seam alles ueber `_request()` fuehrt, ist die `headers`-Operation im
    canonical-Modus deshalb NICHT gleichwertig; das ist eine benannte Abweichung und
    der Grund, warum der Altpfad weiterhin Default bleibt.
    """

    __slots__ = ("url", "status_code", "headers", "text", "total_length", "truncated")

    def __init__(self, payload: dict) -> None:
        if not isinstance(payload, dict):
            raise TypeError(
                "web-scraper lieferte "
                f"{type(payload).__name__} statt dict -- API-Vertrag geaendert?"
            )
        self.url = payload.get("url", "")
        self.status_code = payload.get("status")
        self.text = payload.get("body", "")
        self.total_length = payload.get("length")
        self.truncated = payload.get("truncated", False)
        if "headers" in payload:
            # aus der headers-Operation: vollstaendige Header, gleiche Namen wie im Altpfad
            self.headers = payload["headers"]
        else:
            # aus der get-Operation: nur der Content-Type ist enthalten
            content_type = payload.get("content_type")
            self.headers = {"content-type": content_type} if content_type else {}

os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
if sys.stdout:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if sys.stderr:
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')


from hub._services.ocean_stack_bridge import deprecated_legacy_bach
@deprecated_legacy_bach("ellmos-core")
class WebScrapeHandler(BaseHandler):
    MAX_REDIRECTS = 5
    MAX_RESPONSE_BYTES = 5 * 1024 * 1024
    REQUEST_TIMEOUT = 20

    def __init__(self, base_path_or_app):
        super().__init__(base_path_or_app)
        self.output_dir = self.base_path / "data" / "cache" / "scrape"

    @property
    def profile_name(self) -> str:
        return "web-scrape"

    @property
    def target_file(self) -> Path:
        return self.output_dir

    def get_operations(self) -> dict:
        return {
            "get": "HTTP GET: get <url>",
            "links": "Links extrahieren: links <url>",
            "forms": "Formulare erkennen: forms <url>",
            "screenshot": "Screenshot: screenshot <url> (braucht selenium)",
            "headers": "Response-Headers: headers <url>",
        }

    def handle(self, operation: str, args: List[str], dry_run: bool = False) -> Tuple[bool, str]:
        if not args and operation in ('get', 'links', 'forms', 'screenshot', 'headers'):
            return False, f"URL fehlt: bach web-scrape {operation} <url>"

        if dry_run:
            return True, f"[DRY-RUN] {operation} {' '.join(args)}"

        # Engine-Vertrag auf Aufrufebene, nicht beim Import: der Handler laedt immer,
        # damit `bach web-scrape` seine Operationen listen kann; erst der konkrete
        # Aufruf scheitert laut, wenn `canonical` gewaehlt, aber unerreichbar ist.
        try:
            resolve_engine()
        except EngineConfigError as exc:
            return False, str(exc)

        try:
            if operation == "get":
                return self._get(args[0])
            elif operation == "links":
                return self._links(args[0])
            elif operation == "forms":
                return self._forms(args[0])
            elif operation == "screenshot":
                return self._screenshot(args[0])
            elif operation == "headers":
                return self._headers(args[0])
        except CanonicalEngineUnavailable as exc:
            return False, str(exc)
        else:
            ops = "\n".join(f"  {k}: {v}" for k, v in self.get_operations().items())
            return False, f"Nutzung:\n{ops}"

    def _request(self, url: str, operation: str = "get"):
        """HTTP GET -- ueber den Altpfad oder das kanonische Modul, je nach Engine.

        `operation` waehlt im canonical-Modus die passende Moduloperation. Der Altpfad
        holt ohnehin immer die vollstaendige Antwort und ignoriert den Parameter.
        """
        if resolve_engine() == ENGINE_CANONICAL:
            return self._request_canonical(url, operation)
        return self._request_bundled(url)

    def _request_canonical(self, url: str, operation: str = "get"):
        """Fetch ueber das kanonische Modul `web-scraper`.

        Faellt bewusst NICHT auf den Altpfad zurueck: Die Ausnahme geht nach oben und
        wird in `handle()` zu einer klaren Fehlermeldung.

        Geprueft wird nicht nur, OB sich etwas namens `web_scraper` importieren laesst,
        sondern ob es unseres ist -- siehe CANONICAL_SEAM.
        """
        WebScraper = require_canonical(CANONICAL_SEAM)

        # Alle Schranken dieses Handlers werden mitgegeben, damit beide Engines
        # dieselben Grenzen haben -- insbesondere die Redirect-Grenze, die frueher
        # nicht uebergebbar war und deshalb den Default-Wechsel blockiert hat.
        scraper = WebScraper(
            timeout=self.REQUEST_TIMEOUT,
            max_bytes=self.MAX_RESPONSE_BYTES,
            max_redirects=self.MAX_REDIRECTS,
        )
        # Das Modul bietet je Operation eine eigene Methode; `get` liefert bewusst nur
        # den Content-Type, deshalb holt die headers-Operation ihre Daten direkt dort.
        fetch = scraper.headers if operation == "headers" else scraper.get
        try:
            payload = fetch(url)
        except Exception as exc:  # noqa: BLE001 - Modulfehler wird als Fehlertext gemeldet
            return None, f"web-scraper: {exc}"
        return CanonicalResponse(payload), ""

    def _request_bundled(self, url: str):
        """HTTP GET mit gepinntem DNS-Ziel und geprüften Redirects."""
        try:
            import requests
        except ImportError:
            return None, "requests nicht installiert: pip install requests"

        try:
            headers = {'User-Agent': 'Mozilla/5.0 (BACH WebScrape/1.0)'}
            current_url = url
            redirect_count = 0

            while True:
                hostname, addresses, err = self._resolve_public_target(current_url)
                if not addresses:
                    prefix = "Unsicheres Redirect-Ziel: " if redirect_count else ""
                    return None, prefix + err

                parsed = urlparse(current_url)
                target_ip = addresses[0]
                pinned_host = f"[{target_ip}]" if ":" in target_ip else target_ip
                pinned_netloc = pinned_host
                if parsed.port is not None:
                    pinned_netloc += f":{parsed.port}"
                pinned_url = parsed._replace(netloc=pinned_netloc).geturl()

                host_header = f"[{hostname}]" if ":" in hostname else hostname
                if parsed.port is not None:
                    host_header += f":{parsed.port}"
                request_headers = {**headers, "Host": host_header}

                class PinnedHTTPSAdapter(requests.adapters.HTTPAdapter):
                    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
                        pool_kwargs["assert_hostname"] = hostname
                        pool_kwargs["server_hostname"] = hostname
                        return super().init_poolmanager(
                            connections,
                            maxsize,
                            block=block,
                            **pool_kwargs,
                        )

                with requests.Session() as session:
                    # Environment proxies could resolve or reroute the original host elsewhere.
                    session.trust_env = False
                    if parsed.scheme == "https":
                        session.mount("https://", PinnedHTTPSAdapter())

                    resp = session.get(
                        pinned_url,
                        timeout=self.REQUEST_TIMEOUT,
                        headers=request_headers,
                        allow_redirects=False,
                        verify=True,
                        stream=True,
                    )

                    if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
                        if redirect_count >= self.MAX_REDIRECTS:
                            resp.close()
                            return None, f"Zu viele Redirects (>{self.MAX_REDIRECTS})"
                        next_url = resp.headers.get("Location")
                        if not next_url:
                            resp.close()
                            return None, "Redirect ohne Location-Header"
                        current_url = urljoin(current_url, next_url)
                        redirect_count += 1
                        resp.close()
                        continue

                    try:
                        resp.raise_for_status()
                        self._consume_response_body(resp)
                    except Exception:
                        resp.close()
                        raise
                    # Do not expose the internal IP-pinned transport URL to callers.
                    resp.url = current_url
                    return resp, ""
        except Exception as e:
            return None, str(e)

    def _validate_target_url(self, url: str) -> Tuple[bool, str]:
        _hostname, addresses, err = self._resolve_public_target(url)
        return bool(addresses), err

    def _resolve_public_target(self, url: str) -> Tuple[str, List[str], str]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return "", [], "Nur http/https URLs sind erlaubt"

        if parsed.username is not None or parsed.password is not None:
            return "", [], "Zugangsdaten in URLs sind nicht erlaubt"

        hostname = (parsed.hostname or "").strip().rstrip(".").lower()
        if not hostname:
            return "", [], "URL ohne Hostname"
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError:
            return "", [], "Ungültiger Hostname"
        if hostname in {"localhost"}:
            return "", [], f"Host {hostname} ist nicht erlaubt"

        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError as exc:
            return "", [], f"Ungültiger Port: {exc}"

        try:
            ip = ipaddress.ip_address(hostname)
        except ValueError:
            ip = None

        if ip is not None:
            if not ip.is_global:
                return "", [], f"Host {hostname} zeigt auf ein nicht-öffentliches Ziel"
            return hostname, [str(ip)], ""

        try:
            resolved = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            return "", [], f"Hostname {hostname} konnte nicht aufgelöst werden: {exc}"

        addresses = set()
        for entry in resolved:
            sockaddr = entry[4]
            if not sockaddr:
                continue
            addr = sockaddr[0]
            try:
                resolved_ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            addresses.add(resolved_ip)

        if not addresses:
            return "", [], f"Hostname {hostname} liefert keine prüfbaren IP-Adressen"

        for resolved_ip in addresses:
            if not resolved_ip.is_global:
                return "", [], (
                    f"Hostname {hostname} zeigt auf ein nicht-öffentliches Ziel ({resolved_ip})"
                )

        return hostname, sorted(str(address) for address in addresses), ""

    def _consume_response_body(self, resp) -> None:
        content_length = resp.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > self.MAX_RESPONSE_BYTES:
                    resp.close()
                    raise ValueError(
                        f"Antwort zu groß ({content_length} Bytes > {self.MAX_RESPONSE_BYTES})"
                    )
            except ValueError:
                if content_length.isdigit():
                    raise

        chunks = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > self.MAX_RESPONSE_BYTES:
                resp.close()
                raise ValueError(
                    f"Antwort zu groß ({total} Bytes > {self.MAX_RESPONSE_BYTES})"
                )
            chunks.append(chunk)

        resp._content = b"".join(chunks)
        resp._content_consumed = True

    def _get(self, url: str) -> Tuple[bool, str]:
        """Simple HTTP GET."""
        resp, err = self._request(url)
        if not resp:
            return False, f"Fehler: {err}"

        body = resp.text
        total_len = getattr(resp, "total_length", None)
        if total_len is None:
            total_len = len(body)
        is_truncated = getattr(resp, "truncated", False) or (len(body) > 10000)

        info = f"URL: {resp.url}\nStatus: {resp.status_code}\nContent-Type: {resp.headers.get('content-type', '?')}\nGröße: {total_len} Zeichen\n{'=' * 40}\n\n"

        if is_truncated:
            remaining = total_len - 10000
            return True, info + body[:10000] + f"\n\n... ({remaining} weitere Zeichen)"
        return True, info + body

    def _links(self, url: str) -> Tuple[bool, str]:
        """Alle Links einer Seite extrahieren."""
        resp, err = self._request(url)
        if not resp:
            return False, f"Fehler: {err}"

        # Links mit Regex extrahieren
        links = re.findall(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', resp.text, re.IGNORECASE | re.DOTALL)

        if not links:
            return True, f"Keine Links auf {url}"

        # Bereinigen
        from urllib.parse import urljoin
        results = []
        seen = set()
        for href, text in links:
            href = urljoin(url, href)
            text = re.sub(r'<[^>]+>', '', text).strip()[:60]
            if href not in seen and not href.startswith(('javascript:', 'mailto:', '#')):
                seen.add(href)
                results.append(f"  {text or '(kein Text)'}\n    {href}")

        header = f"Links auf {url} ({len(results)} gefunden)\n{'=' * 40}\n"
        return True, header + "\n".join(results[:50])

    def _forms(self, url: str) -> Tuple[bool, str]:
        """Formular-Felder erkennen."""
        resp, err = self._request(url)
        if not resp:
            return False, f"Fehler: {err}"

        forms = re.findall(r'<form[^>]*>(.*?)</form>', resp.text, re.DOTALL | re.IGNORECASE)
        if not forms:
            return True, f"Keine Formulare auf {url}"

        results = []
        for i, form_html in enumerate(forms):
            # Action und Method
            action = re.search(r'action=["\']([^"\']*)["\']', form_html, re.IGNORECASE)
            method = re.search(r'method=["\']([^"\']*)["\']', form_html, re.IGNORECASE)

            fields = []
            # Input-Felder
            for inp in re.finditer(r'<input[^>]+>', form_html, re.IGNORECASE):
                tag = inp.group()
                name = re.search(r'name=["\']([^"\']*)["\']', tag)
                itype = re.search(r'type=["\']([^"\']*)["\']', tag)
                fields.append(f"    input[{itype.group(1) if itype else 'text'}] name={name.group(1) if name else '?'}")

            # Textarea
            for ta in re.finditer(r'<textarea[^>]*name=["\']([^"\']*)["\']', form_html, re.IGNORECASE):
                fields.append(f"    textarea name={ta.group(1)}")

            # Select
            for sel in re.finditer(r'<select[^>]*name=["\']([^"\']*)["\']', form_html, re.IGNORECASE):
                fields.append(f"    select name={sel.group(1)}")

            results.append(
                f"  Form #{i + 1}: action={action.group(1) if action else '?'} method={method.group(1) if method else 'GET'}\n"
                + "\n".join(fields)
            )

        header = f"Formulare auf {url} ({len(forms)} gefunden)\n{'=' * 40}\n"
        return True, header + "\n\n".join(results)

    def _screenshot(self, url: str) -> Tuple[bool, str]:
        """Sicher abgerufene Seite ohne weitere Browser-Netzwerkzugriffe rendern."""
        ok, err = self._validate_target_url(url)
        if not ok:
            return False, f"Unsicheres Screenshot-Ziel: {err}"

        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
        except ImportError:
            return False, "selenium nicht installiert: pip install selenium\nFür Screenshots wird ein Browser-Driver benötigt."

        resp, err = self._request(url)
        if not resp:
            return False, f"Fehler: {err}"

        self.output_dir.mkdir(parents=True, exist_ok=True)
        out_file = self.output_dir / f"screenshot_{hash(url) & 0xFFFFFF:06x}.png"

        driver = None
        try:
            options = Options()
            options.add_argument('--headless')
            options.add_argument('--no-sandbox')
            options.add_argument('--window-size=1280,1024')
            options.add_experimental_option(
                "prefs",
                {"profile.managed_default_content_settings.javascript": 2},
            )
            driver = webdriver.Chrome(options=options)
            driver.execute_cdp_cmd("Network.enable", {})
            driver.execute_cdp_cmd("Network.setBlockedURLs", {"urls": ["*"]})
            driver.get("about:blank")
            frame_tree = driver.execute_cdp_cmd("Page.getFrameTree", {})
            driver.execute_cdp_cmd(
                "Page.setDocumentContent",
                {"frameId": frame_tree["frameTree"]["frame"]["id"], "html": resp.text},
            )
            driver.save_screenshot(str(out_file))
            return True, f"Screenshot gespeichert: {out_file}"
        except Exception as e:
            return False, f"Screenshot fehlgeschlagen: {e}"
        finally:
            if driver is not None:
                driver.quit()

    def _headers(self, url: str) -> Tuple[bool, str]:
        """Response-Headers anzeigen."""
        resp, err = self._request(url, operation="headers")
        if not resp:
            return False, f"Fehler: {err}"

        lines = [
            f"Headers für {resp.url}",
            f"Status: {resp.status_code}",
            "=" * 40,
        ]
        for k, v in resp.headers.items():
            lines.append(f"  {k}: {v}")

        return True, "\n".join(lines)
