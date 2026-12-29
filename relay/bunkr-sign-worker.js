// Bunkr sign relay: signing request leaves from Cloudflare IP, not the VPS.
// Deploy as a Cloudflare Worker named: bunkr-sign
// Optional secret RELAY_KEY: if set, requests must send header x-relay-key.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.searchParams.get("path");
    if (!path) return new Response("missing path", { status: 400 });
    if (env.RELAY_KEY && request.headers.get("x-relay-key") !== env.RELAY_KEY)
      return new Response("forbidden", { status: 403 });
    const target = "https://glb-apisign.cdn.cr/sign?path=" + encodeURIComponent(path);
    const resp = await fetch(target, {
      headers: {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://dl.bunkr.cr/",
        "Origin": "https://dl.bunkr.cr",
        "Accept": "application/json, text/plain, */*",
      },
    });
    return new Response(await resp.text(), {
      status: resp.status,
      headers: { "content-type": "application/json" },
    });
  },
};
