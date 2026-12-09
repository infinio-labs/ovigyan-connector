"""One way to call the school's site: it never follows a redirect.

Python's `urllib` keeps the Authorization header when it follows a redirect, even to another host or to plain http, so a
redirect from (or in front of) the school's site would hand the connector's credential to whoever it points at. The site's
API never redirects, so a redirect is treated as an error.
"""
from __future__ import annotations

import urllib.error
import urllib.request


class _Refuse(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl} refused", headers, fp)


_OPENER = urllib.request.build_opener(_Refuse)


def open_url(request: urllib.request.Request, timeout: float):
    """Like `urllib.request.urlopen`, but a 3xx answer raises HTTPError instead of being followed."""
    return _OPENER.open(request, timeout=timeout)
