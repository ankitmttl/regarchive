"""Polite HTTP fetching: per-host rate limit, robots.txt, retries, TLS fallback, optional browser rendering."""
from __future__ import annotations

import datetime as dt
import json
import logging
import queue
import re
import threading
import time
import urllib.parse
import urllib.robotparser
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA = ("regscraper/1.0 (archive of public Indian electricity regulatory orders; "
      "contact: {contact})")


class FetchError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


@dataclass
class Response:
    url: str            # final URL after redirects
    status: int
    content_type: str
    body: bytes
    insecure: bool = False
    rendered: bool = False

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


RENDER_COST = 3 * 2**20  # a rendered page through the proxy, with its images and scripts (estimate)


ROBOTS_HOLD_DAYS = 30  # RFC 9309 2.3.1.4: a robots.txt erroring this long with no good copy is taken as absent
DEAD_AFTER = 3  # consecutive connect timeouts before a host is skipped for the rest of the slice


class Fetcher:
    def __init__(self, contact: str = "unset", delay: float = 1.5, timeout: float = 45,
                 max_bytes: int = 100 * 2**20, obey_robots: bool = True,
                 proxy: str | None = None, proxy_hosts: frozenset[str] = frozenset(),
                 robots_dir: str | Path | None = None):
        self.delay = delay
        self.robots_dir = robots_dir
        # Geo-blocked hosts go through an India-based HTTP proxy (INDIA_PROXY); everything else goes direct.
        # The URL may carry credentials, so it is never logged.
        self.proxy = proxy or None
        self.proxy_hosts = frozenset(h.lower() for h in proxy_hosts) if self.proxy else frozenset()
        # Paid proxies bill per GB: stop using the proxy once this run's share of the monthly allowance
        # is spent (None = no cap). Rendered pages pull images/scripts too, so they count as RENDER_COST.
        self.proxy_budget: int | None = None
        self.proxy_used = 0
        self.timeout = timeout
        self.max_bytes = max_bytes
        # `timeout` is per read, so a server trickling bytes never times out: on 31-Dec one DERC file held the
        # berc,derc shard ~20 min past its slice budget until the job was cancelled (slice 52918792719, 60-min
        # timeout) and its work since the last save was lost. A whole transfer now gets at most `max_seconds`,
        # and none runs past `stop_at` (time.monotonic(); set by the pipeline to the slice's processing end).
        self.max_seconds: float = 600
        self.stop_at: float | None = None
        self.obey_robots = obey_robots
        self.ua = UA.format(contact=contact)
        self._local = threading.local()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._robots_hold: dict[str, str] = {}   # origin -> why its robots.txt holds it (undefined, RFC 9309)
        self.robots_notes: dict[str, str] = {}   # origin -> robots.txt erroring but resolved (cached copy, 30 days)
        # hosts whose certificate failed verification this slice: go straight to the unverified request.
        # A failed check costs ~12 s of urllib3 retries with back-off, while holding the host's turn; on 23-Dec it
        # was paid on every request to APTEL, GERC, KERC, TNERC, NERC, AERC, WBERC...
        self._bad_tls: set[str] = set()
        # hosts that refused a connection (connect timeout, after urllib3's retries) this slice: fail fast after that.
        # 23-Dec: herc.gov.in spent ~13.5 min of the crawl on three seeds timing out, so 5 sites missed their crawl.
        self._dead: set[str] = set()
        self._https: set[str] = set()   # hosts whose http:// links only work as https:// (29-Dec: OERC)
        self._connect_fails: dict[str, int] = {}
        self._meta = threading.Lock()
        self.stats: Counter = Counter()  # "<host> <kind>" -> count
        self._renderer: Renderer | None = None

    def proxy_exhausted(self, url: str) -> bool:
        return (self.proxies_for(url) is not None and self.proxy_budget is not None
                and self.proxy_used >= self.proxy_budget)

    def _charge_proxy(self, url: str, n: int) -> None:
        if self.proxies_for(url) is not None:
            with self._meta:
                self.proxy_used += n

    def proxies_for(self, url: str) -> dict | None:
        if self.proxy and urlsplit(url).netloc.lower() in self.proxy_hosts:
            return {"http": self.proxy, "https": self.proxy}
        return None

    # -- plumbing ---------------------------------------------------------
    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = requests.Session()
            retry = Retry(total=3, connect=3, read=2, backoff_factor=2,
                          status_forcelist=(429, 500, 502, 503, 504), allowed_methods=("GET", "HEAD"),
                          respect_retry_after_header=True)
            s.mount("http://", HTTPAdapter(max_retries=retry))
            s.mount("https://", HTTPAdapter(max_retries=retry))
            s.headers.update({"User-Agent": self.ua, "Accept-Language": "en-IN,en;q=0.9"})
            self._local.s = s
        return s

    def _wait_turn(self, host: str) -> threading.Lock:
        with self._meta:
            lock = self._host_locks.setdefault(host, threading.Lock())
        lock.acquire()
        gap = time.monotonic() - self._host_last.get(host, 0)
        if gap < self.delay:
            time.sleep(self.delay - gap)
        return lock

    def _done(self, host: str, lock: threading.Lock) -> None:
        self._host_last[host] = time.monotonic()
        lock.release()

    def _note(self, host: str, kind: str) -> None:
        with self._meta:
            self.stats[f"{host} {kind}"] += 1

    # -- robots.txt (RFC 9309) ----------------------------------------------------------------------------
    # 31-Dec: every unreadable robots.txt used to mean "allowed" – a 5xx (DHBVN/UHBVN's Liferay error page),
    # a 403 and a timeout alike. Each answer is now classified once, for every host:
    #   200 text                -> its rules (kept on disk as the host's last good copy)
    #   404/410/other 4xx, or a 200 HTML page (soft 404) -> none: everything allowed (RFC 2.3.1.3)
    #   401/403                 -> forbidden: everything disallowed (an access block is a deliberate signal)
    #   5xx or a network error  -> undefined: "MUST assume complete disallow" (RFC 2.3.1.4). The host is HELD,
    #       not blocked: its files wait in the queue without spending attempts and its links are still queued.
    #       While held, a last good copy is used if there is one (RFC 2.4); with none, after
    #       ROBOTS_HOLD_DAYS of errors the robots.txt is taken as absent (RFC 2.3.1.4's "MAY", 30 days).
    # The answer per host lives in data/state/robots/<host>.json, so the 30 days and the last good copy carry
    # over between slices, shards and runners. No per-site decision is needed.

    def _robots_file(self, key: str) -> Path | None:
        if not self.robots_dir:
            return None
        return Path(self.robots_dir) / (urlsplit(key).netloc.lower().replace(":", "_") + ".json")

    def _robots_saved(self, key: str) -> dict:
        p = self._robots_file(key)
        try:
            return json.loads(p.read_text()) if p and p.exists() else {}
        except (OSError, ValueError):
            return {}

    def _robots_save(self, key: str, saved: dict, new: dict) -> None:
        p = self._robots_file(key)
        if not p or {k: v for k, v in saved.items() if k != "checked"} == {k: v for k, v in new.items() if k != "checked"}:
            return   # only changes are written, so slices don't churn the repo
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(new, indent=1, sort_keys=True) + "\n")

    def _robots_fetch(self, key: str) -> tuple[str, str]:
        """(kind, text-or-detail) for a host's robots.txt as served now."""
        try:
            r = self._get(key + "/robots.txt", tls_fallback=True, check_robots=False, limit=512 * 1024)
        except FetchError as e:
            m = re.fullmatch(r"http_(\d{3})", e.kind)
            if m and m.group(1) in ("401", "403"):
                return "forbidden", f"robots.txt answers HTTP {m.group(1)}"
            if m:
                return "none", f"robots.txt answers HTTP {m.group(1)}"
            if e.kind in ("out_of_time", "proxy_budget"):
                return "unchecked", e.kind
            return "undefined", ("robots.txt answers HTTP 5xx" if e.kind == "http_5xx"
                                 else f"robots.txt unreachable ({e.kind})")
        if "html" in r.content_type:
            return "none", "robots.txt is an HTML page (no robots.txt)"
        return "rules", r.text

    def _robots_load(self, key: str) -> None:
        kind, text = self._robots_fetch(key)
        saved = self._robots_saved(key)
        today = dt.date.today()
        rp, hold = None, None
        if kind in ("rules", "none", "forbidden"):
            new = {"kind": kind, "checked": today.isoformat()}
            if kind == "rules":
                new["text"] = text
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(text.splitlines())
            elif kind == "forbidden":
                rp = urllib.robotparser.RobotFileParser()
                rp.disallow_all = True
            self._robots_save(key, saved, new)
            note = None
        else:
            note = None
            last = saved.get("kind")
            since = saved.get("undefined_since") or today.isoformat()
            if kind == "undefined" and not saved.get("undefined_since"):
                self._robots_save(key, saved, {**saved, "undefined_since": since, "error": text})
            if last == "rules":
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(saved.get("text", "").splitlines())
                note = f"{text} since {since}; using the last good copy ({saved.get('checked')})"
            elif last == "forbidden":
                rp = urllib.robotparser.RobotFileParser()
                rp.disallow_all = True
                note = f"{text} since {since}; last answer was 401/403"
            elif last == "none":
                note = f"{text} since {since}; earlier there was no robots.txt"
            elif kind == "undefined" and (today - dt.date.fromisoformat(since)).days >= ROBOTS_HOLD_DAYS:
                note = f"{text} since {since} ({ROBOTS_HOLD_DAYS}+ days) – taken as absent (RFC 9309 2.3.1.4)"
            else:
                hold = (f"{text} since {since} – held (RFC 9309: assume disallow); "
                        + (f"retried each slice, taken as absent from "
                           f"{dt.date.fromisoformat(since) + dt.timedelta(days=ROBOTS_HOLD_DAYS)} if it never answers"
                           if kind == "undefined" else "retried next slice"))
            if note:
                log.warning("%s: %s", key, note)
        with self._meta:
            self._robots[key] = rp
            if hold:
                self._robots_hold[key] = hold
            if note:
                self.robots_notes[key] = note

    def robots_verdict(self, url: str) -> str:
        """allow | disallow | hold (robots.txt undefined: wait, don't fail)."""
        if not self.obey_robots:
            return "allow"
        parts = urlsplit(url)
        key = f"{parts.scheme}://{parts.netloc}"
        with self._meta:
            known = key in self._robots
        if not known:
            self._robots_load(key)
        if key in self._robots_hold:
            return "hold"
        rp = self._robots[key]
        return "allow" if rp is None or rp.can_fetch(self.ua, url) else "disallow"

    def allowed(self, url: str) -> bool:
        return self.robots_verdict(url) == "allow"

    def robots_held(self) -> dict[str, str]:
        """host -> why its robots.txt holds it this slice."""
        return {urlsplit(k).netloc: v for k, v in self._robots_hold.items()}

    def robots_rule(self, url: str) -> str | None:
        """The robots.txt rule that blocks `url` for our user agent, e.g. "User-agent: * / Disallow: /",
        so the health report says why a site was skipped instead of just "robots"."""
        parts = urlsplit(url)
        rp = self._robots.get(f"{parts.scheme}://{parts.netloc}")
        if rp is None or rp.can_fetch(self.ua, url):
            return None
        path = urllib.parse.quote(urllib.parse.unquote(parts.path or "/")) or "/"
        entries = [e for e in rp.entries if e.applies_to(self.ua)]
        if not entries:  # the "*" group (kept in entries or as default_entry, depending on Python version)
            entries = [e for e in rp.entries if "*" in e.useragents] + ([rp.default_entry] if rp.default_entry else [])
        for e in entries:
            # longest matching rule wins (newer Pythons return the match length, older ones a bool)
            hits = [(int(m), line) for line in e.rulelines if (m := line.applies_to(path))]
            if hits:
                _, line = max(hits, key=lambda h: h[0])
                if not line.allowance:
                    return f"User-agent: {', '.join(e.useragents)} / Disallow: {line.path}"
                return None
        if rp.disallow_all:
            return "robots.txt answers 401/403 – treated as disallow-all"
        return "disallowed by robots.txt"

    # -- public -----------------------------------------------------------
    def get(self, url: str, tls_fallback: bool = True, limit: int | None = None) -> Response:
        # An http:// link whose port 80 no longer answers is tried once as https:// (29-Dec: OERC's case pages
        # link orders as http://www.orierc.org/ORDERS/...; http timed out, https served them). After one
        # success, later http:// links of that host go straight to https for the rest of the slice.
        host = urlsplit(url).netloc.lower()
        if url.startswith("http://") and host in self._https:
            url = "https://" + url[7:]
        try:
            return self._get(url, tls_fallback=tls_fallback, check_robots=True, limit=limit)
        except FetchError as e:
            if not url.startswith("http://") or e.kind not in ("timeout", "connect"):
                raise
            try:
                r = self._get("https://" + url[7:], tls_fallback=tls_fallback, check_robots=True, limit=limit)
            except FetchError:
                raise e from None
            with self._meta:
                self._https.add(host)
            log.info("%s: http:// unreachable, using https:// for the rest of this slice", host)
            return r

    def _get(self, url: str, tls_fallback: bool, check_robots: bool, limit: int | None) -> Response:
        host = urlsplit(url).netloc.lower()
        if check_robots:
            verdict = self.robots_verdict(url)
            if verdict == "hold":
                self._note(host, "robots_unavailable")
                raise FetchError("robots_unavailable", self._robots_hold.get(f"{urlsplit(url).scheme}://{urlsplit(url).netloc}", ""))
            if verdict == "disallow":
                self._note(host, "robots_disallowed")
                raise FetchError("robots", url)
        if self.proxy_exhausted(url):
            self._note(host, "proxy_budget")
            raise FetchError("proxy_budget", "India proxy allowance for this month is used up")
        if host in self._dead:
            self._note(host, "skipped_unreachable")
            raise FetchError("host_unreachable", f"{host} refused connections repeatedly earlier in this slice")
        limit = limit or self.max_bytes
        lock = self._wait_turn(host)
        try:
            tries = (True, False) if tls_fallback else (True,)
            if tls_fallback and host in self._bad_tls:
                tries = (False,)
            for verify in tries:
                start = time.monotonic()
                if self.stop_at is not None and start > self.stop_at:
                    raise FetchError("out_of_time", "the slice's time is up")
                cap = start + self.max_seconds
                try:
                    with self._session().get(url, timeout=self.timeout, stream=True, verify=verify,
                                             allow_redirects=True, proxies=self.proxies_for(url)) as r:
                        size = int(r.headers.get("Content-Length") or 0)
                        if size > limit:
                            raise FetchError("too_large", f"{size} bytes")
                        chunks, got = [], 0
                        for chunk in r.iter_content(65536):
                            now = time.monotonic()
                            if self.stop_at is not None and now > self.stop_at:
                                self._note(host, "out_of_time")
                                raise FetchError("out_of_time", f"stopped at the slice's end after {got} bytes")
                            if now > cap:
                                self._note(host, "slow")
                                raise FetchError("slow", f"{got} bytes in {round(now - start)} s")
                            got += len(chunk)
                            self._charge_proxy(url, len(chunk))
                            if got > limit:
                                raise FetchError("too_large", f">{limit} bytes")
                            chunks.append(chunk)
                        if r.status_code >= 400:
                            kind = f"http_{r.status_code}" if r.status_code < 500 else "http_5xx"
                            self._note(host, kind)
                            raise FetchError(kind, url)
                        self._note(host, "ok" if verify else "ok_insecure_tls")
                        self._connect_fails.pop(host, None)
                        return Response(r.url, r.status_code, r.headers.get("Content-Type", "").lower(),
                                        b"".join(chunks), insecure=not verify)
                except requests.exceptions.SSLError as e:
                    if verify and tls_fallback:
                        log.warning("TLS verification failed for %s, retrying without (and for the rest of this "
                                    "slice): %s", host, e)
                        with self._meta:
                            self._bad_tls.add(host)
                        continue
                    self._note(host, "tls")
                    raise FetchError("tls", str(e)[:200]) from e
            raise FetchError("tls", "unreachable")  # pragma: no cover
        except requests.exceptions.ConnectTimeout as e:
            # one connect timeout used to mark the host dead for the whole slice: every later file of it then
            # "timed out" without a request and spent an attempt (28-Dec: 515 OERC files failed this way after
            # a single hiccup). Now it takes three in a row, and a success clears the count.
            with self._meta:
                self._connect_fails[host] = self._connect_fails.get(host, 0) + 1
                if self._connect_fails[host] >= DEAD_AFTER:
                    self._dead.add(host)
            self._note(host, "timeout")
            raise FetchError("timeout", str(e)[:200]) from e
        except requests.exceptions.Timeout as e:
            self._note(host, "timeout")
            raise FetchError("timeout", str(e)[:200]) from e
        except requests.exceptions.ProxyError as e:
            self._note(host, "proxy")
            raise FetchError("proxy", "India proxy unreachable or refused the request") from e
        except requests.exceptions.ConnectionError as e:
            self._note(host, "connect")
            raise FetchError("connect", str(e)[:200]) from e
        except requests.exceptions.RetryError as e:
            self._note(host, "http_retry_exhausted")
            raise FetchError("http_5xx", str(e)[:200]) from e
        except requests.exceptions.TooManyRedirects as e:
            # 27-Dec: one site's redirect loop escaped as an uncaught exception and killed a whole India slice
            self._note(host, "redirect_loop")
            raise FetchError("redirect_loop", str(e)[:200]) from e
        except requests.exceptions.RequestException as e:   # anything else requests can raise (invalid URL, chunked...)
            self._note(host, "request_error")
            raise FetchError("request_error", f"{type(e).__name__}: {str(e)[:180]}") from e
        finally:
            self._done(host, lock)

    def post_form(self, url: str, fields: dict, tls_fallback: bool = True, form_id: str = "",
                  ajax: bool = False) -> Response:
        """Load a listing page, then submit its (first) form with the page's hidden fields plus `fields`, as a
        browser does when a year is picked and Search pressed (ASP.NET postback). Public search forms only: no
        login, no captcha. The response's url carries the fields as a fragment, so each year is its own page."""
        from bs4 import BeautifulSoup
        first = self.get(url, tls_fallback=tls_fallback)
        soup = BeautifulSoup(first.text, "lxml")
        # the form asked for by id / Drupal selector (31-Dec: APTEL's first form is the language dropdown)
        if form_id:
            form = soup.find("form", id=form_id) or soup.find("form", attrs={"data-drupal-selector": form_id})
        else:
            # the form that holds the fields being posted (31-Dec: CSERC's year select is in its third form,
            # after the site search and a keyword search); else the first
            forms = soup.find_all("form")
            form = next((fm for fm in forms if all(fm.find(attrs={"name": k}) for k in fields)), None) or \
                (forms[0] if forms else None)
        if form is None:
            raise FetchError("no_form", url)
        data = form_controls(form)
        data.update(fields)
        page_action = action = urllib.parse.urljoin(first.url, form.get("action") or first.url)
        headers = {"Referer": first.url}
        if ajax:
            # 31-Dec: APTEL's Submit is a Drupal AJAX element; a plain POST only redraws the empty form. The browser
            # posts to <action>?ajax_form=1 with the triggering button named, and gets JSON commands back.
            action += ("&" if "?" in action else "?") + "ajax_form=1"
            button = form.find("input", attrs={"type": "submit"})
            name = button.get("name", "op") if button else "op"
            data |= {"_drupal_ajax": "1", "_triggering_element_name": name,
                     "_triggering_element_value": fields.get(name) or (button.get("value", "") if button else "")}
            headers |= {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*"}
        host = urlsplit(action).netloc.lower()
        if not self.allowed(action):
            self._note(host, "robots_disallowed")
            raise FetchError("robots", action)
        verify = not (first.insecure or host in self._bad_tls)
        lock = self._wait_turn(host)
        try:
            r = self._session().post(action, data=data, timeout=self.timeout, verify=verify,
                                     proxies=self.proxies_for(action), headers=headers)
        except requests.exceptions.Timeout as e:
            self._note(host, "timeout")
            raise FetchError("timeout", str(e)[:200]) from e
        except requests.exceptions.RequestException as e:
            self._note(host, "connect")
            raise FetchError("connect", str(e)[:200]) from e
        finally:
            self._done(host, lock)
        self._charge_proxy(action, len(r.content))
        if r.status_code >= 400:
            kind = f"http_{r.status_code}" if r.status_code < 500 else "http_5xx"
            self._note(host, kind)
            raise FetchError(kind, action)
        self._note(host, "ok_form")
        tag = urllib.parse.urlencode(sorted(fields.items()))
        if ajax:
            return Response(f"{page_action.split('#')[0]}#{tag}", r.status_code, "text/html",
                            _ajax_html(r.content), insecure=not verify)
        return Response(f"{r.url.split('#')[0]}#{tag}", r.status_code, r.headers.get("Content-Type", "").lower(),
                        r.content, insecure=not verify)

    def render(self, url: str) -> Response:
        """Fetch through a headless browser (for pages built by JavaScript)."""
        if not self.allowed(url):
            raise FetchError("robots", url)
        if self.proxy_exhausted(url):
            raise FetchError("proxy_budget", "India proxy allowance for this month is used up")
        self._charge_proxy(url, RENDER_COST)
        if self._renderer is None:
            with self._meta:
                if self._renderer is None:
                    self._renderer = Renderer(self.ua, self.proxy)
        host = urlsplit(url).netloc.lower()
        lock = self._wait_turn(host)
        try:
            html, final = self._renderer.render(url, self.timeout, proxied=self.proxies_for(url) is not None)
            self._note(host, "rendered")
            return Response(final, 200, "text/html", html.encode(), rendered=True)
        except FetchError:
            self._note(host, "render_failed")
            raise
        finally:
            self._done(host, lock)

    def close(self) -> None:
        if self._renderer:
            self._renderer.close()


class Renderer:
    """Runs Playwright on one dedicated thread (its sync API is not thread-safe)."""

    def __init__(self, ua: str, proxy: str | None = None):
        self._q: queue.Queue = queue.Queue()
        self._ua = ua
        self._proxy = proxy
        self._ready = threading.Event()
        self._err: Exception | None = None
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        self._ready.wait(120)
        if self._err:
            raise FetchError("render_unavailable", str(self._err))

    def _run(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch()
            ctx = browser.new_context(user_agent=self._ua, ignore_https_errors=True)
            pctx = browser.new_context(user_agent=self._ua, ignore_https_errors=True,
                                       proxy=_playwright_proxy(self._proxy)) if self._proxy else None
        except Exception as e:  # playwright missing or browser not installed
            self._err = e
            self._ready.set()
            return
        self._ready.set()
        while True:
            job = self._q.get()
            if job is None:
                break
            url, timeout, box, done, proxied = job
            page = (pctx if proxied and pctx else ctx).new_page()
            try:
                # many gov sites never go network-idle (analytics, chat widgets): wait for the DOM, then a beat
                page.goto(url, timeout=timeout * 1000, wait_until="domcontentloaded")
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                box.append((page.content(), page.url))
            except Exception as e:
                box.append(e)
            finally:
                page.close()
                done.set()
        ctx.close()
        if pctx:
            pctx.close()
        browser.close()
        pw.stop()

    def render(self, url: str, timeout: float, proxied: bool = False) -> tuple[str, str]:
        box: list = []
        done = threading.Event()
        self._q.put((url, timeout, box, done, proxied))
        if not done.wait(timeout + 30):
            raise FetchError("timeout", "render")
        if isinstance(box[0], Exception):
            raise FetchError(_render_kind(box[0]), str(box[0])[:200])
        return box[0]

    def close(self) -> None:
        self._q.put(None)
        self._t.join(30)


def _render_kind(e: Exception) -> str:
    """A browser error as the kind a plain fetch would report, so a slow or unreachable site counts as down
    (31-Dec: KSERC's pages timed out from the hosted runner and the report said only "render_failed")."""
    msg = str(e)
    if type(e).__name__ == "TimeoutError" or "Timeout" in msg and "exceeded" in msg or "ERR_TIMED_OUT" in msg:
        return "timeout"
    if re.search(r"net::ERR_(CONNECTION_|NAME_NOT_RESOLVED|ADDRESS_UNREACHABLE|INTERNET_DISCONNECTED|NETWORK_)", msg):
        return "connect"
    return "render_failed"


def _playwright_proxy(url: str) -> dict:
    """http://user:pass@host:port -> Playwright's {"server", "username", "password"}."""
    p = urlsplit(url)
    out = {"server": f"{p.scheme}://{p.hostname}:{p.port}" if p.port else f"{p.scheme}://{p.hostname}"}
    if p.username:
        out["username"] = urllib.parse.unquote(p.username)
        out["password"] = urllib.parse.unquote(p.password or "")
    return out


def form_controls(form) -> dict:
    """The fields a browser submits with a form (31-Dec: CSERC's year list): hidden and text-like inputs with
    their values (empty ones too), checked boxes and radios, each select's selected (else first) option and
    textareas; never buttons, files or passwords. CSERC's CodeIgniter form rejects a post without its empty
    date fields ("The From Date must be in format dd-mm-yyyy") and then lists the default year for every year."""
    data: dict = {}
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name or el.has_attr("disabled"):
            continue
        if el.name == "input":
            kind = (el.get("type") or "text").lower()
            if kind in ("submit", "button", "image", "reset", "file", "password"):
                continue
            if kind in ("checkbox", "radio") and not el.has_attr("checked"):
                continue
            data.setdefault(name, el.get("value", "on" if kind in ("checkbox", "radio") else ""))
        elif el.name == "select":
            opts = el.find_all("option")
            pick = next((o for o in opts if o.has_attr("selected")), None)
            if pick is None and opts and not el.has_attr("multiple"):
                pick = opts[0]
            if pick is not None:
                data.setdefault(name, pick.get("value", pick.get_text(strip=True)))
        else:
            data.setdefault(name, el.get_text())
    return data


def _ajax_html(body: bytes) -> bytes:
    """The HTML a Drupal AJAX response inserts into the page (its commands' "data"), as one page."""
    try:
        cmds = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return body   # not JSON after all: read it as served
    parts = [c["data"] for c in cmds if isinstance(c, dict) and isinstance(c.get("data"), str)]
    return ("<html><body>" + "\n".join(parts) + "</body></html>").encode()
