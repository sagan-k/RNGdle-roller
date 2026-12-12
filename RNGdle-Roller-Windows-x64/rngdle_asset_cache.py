"""Reuse public, versioned game assets across private browser contexts."""

import re
from collections import OrderedDict

from playwright.async_api import Error

ASSET_URL = re.compile(
    r"^https://www\.rngdle\.com/_next/static/(?:chunks|media)/"
    r"(?:turbopack-)?[a-f0-9]{8,}[.\w-]*\.(?:js|css|woff2)$",
    re.I,
)
MAX_ENTRY = 3 * 1024 * 1024
MAX_CACHE = 18 * 1024 * 1024
TRANSPORT_HEADERS = {
    "connection", "content-encoding", "content-length", "keep-alive",
    "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade",
}


class AssetCache:
    def __init__(self):
        self.assets = OrderedDict()
        self.bytes = 0

    async def attach(self, context):
        # Warm up passively, so cold and ineligible requests retain Chromium's normal path.
        if self.assets:
            await context.route(ASSET_URL, self.serve)
        context.on("requestfinished", self.remember)

    @staticmethod
    def eligible_request(request):
        return request.method == "GET" and not (
            {"authorization", "cookie", "range", "if-modified-since", "if-none-match"}
            & request.headers.keys()
        )

    async def serve(self, route):
        request = route.request
        entry = self.assets.get(request.url)
        if entry is None or not self.eligible_request(request):
            await route.continue_()
            return
        headers, body = entry
        self.assets.move_to_end(request.url)
        await route.fulfill(status=200, headers=headers, body=body)

    async def remember(self, request):
        url = request.url
        if url in self.assets or not ASSET_URL.fullmatch(url) or not self.eligible_request(request):
            return
        try:
            response = await request.response()
            if response is None or response.status != 200:
                return
            headers = await response.all_headers()
            directives = {part.strip().lower() for part in headers.get("cache-control", "").split(",")}
            vary = {part.strip().lower() for part in headers.get("vary", "").split(",") if part.strip()}
            content_length = headers.get("content-length", "0")
            if (not {"public", "immutable"} <= directives
                    or directives & {"no-cache", "no-store", "private"}
                    or vary - {"accept-encoding"} or "set-cookie" in headers
                    or len(content_length) > 10 or not content_length.isdecimal()
                    or int(content_length) > MAX_ENTRY):
                return
            body = await response.body()
        except Error:
            return
        if not body or len(body) > min(MAX_ENTRY, MAX_CACHE) or url in self.assets:
            return
        while self.bytes + len(body) > MAX_CACHE:
            _, (_, old_body) = self.assets.popitem(last=False)
            self.bytes -= len(old_body)
        # The response body is decoded by Chromium. Replay it without wire encodings.
        self.assets[url] = ({key: value for key, value in headers.items() if key not in TRANSPORT_HEADERS}, body)
        self.bytes += len(body)
