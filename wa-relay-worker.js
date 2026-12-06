// WitAnime relay Worker (2026-12-06): resolves one episode to a
// downloadable host URL. Botkeep egress is IP-blocked on the
// witanime.site /sources endpoint; this Worker runs on
// Cloudflare's network instead. GET ?slug=&ep= -> {host, quality}
export default {
  async fetch(request) {
    const url = new URL(request.url);
    const slug = url.searchParams.get("slug") || "";
    const ep = url.searchParams.get("ep") || "1";
    if (!/^[a-z0-9][a-z0-9-]*$/.test(slug) || !/^\d+$/.test(ep)) {
      return Response.json({host: null, error: "bad params"}, {status: 400});
    }
    const base = "https://witanime.site";
    const watch = `${base}/watch/${slug}/${ep}`;
    const ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
    const jar = new Map();
    const eat = (h) => {
      const sc = h.get("set-cookie") || "";
      for (const part of sc.split(/,(?=[^;]+?=)/)) {
        const kv = part.split(";")[0].trim();
        const i = kv.indexOf("=");
        if (i > 0) jar.set(kv.slice(0, i), kv.slice(i + 1));
      }
    };
    const cookieHdr = () =>
      [...jar.entries()].map(([k, v]) => `${k}=${v}`).join("; ");
    const r1 = await fetch(watch, {headers: {
      "User-Agent": ua, "Referer": base + "/",
      "Accept-Language": "ar,en;q=0.8"}});
    eat(r1.headers);
    const html = await r1.text();
    const m = html.match(/name="csrf-token" content="([^"]+)"/);
    const csrf = m ? m[1] : "";
    const r2 = await fetch(`${watch}/sources`, {method: "POST",
      headers: {"Accept": "application/json",
        "X-CSRF-TOKEN": csrf, "Referer": watch,
        "User-Agent": ua, "Cookie": cookieHdr()}});
    eat(r2.headers);
    if (r2.status !== 200) {
      return Response.json({host: null, watch: r1.status,
        sources: r2.status});
    }
    const data = await r2.json();
    const downloads = data.downloads || {};
    const players = data.players || {};
    let token = null, quality = "", kind = "download-source";
    for (const q of ["HD", "FHD", "SD", "4K"]) {
      for (const [src, k] of [[downloads, "download-source"],
                              [players, "stream-source"]]) {
        const entries = src[q] || [];
        for (const e of entries) {
          if (e && e.token) { token = e.token; quality = q; kind = k; break; }
        }
        if (token) break;
      }
      if (token) break;
    }
    if (!token) return Response.json({host: null, sources: 200,
      error: "no token"});
    const r3 = await fetch(`${base}/watch/${kind}/${token}`,
      {method: "POST", redirect: "manual", headers: {
        "Accept": "application/json", "X-CSRF-TOKEN": csrf,
        "Referer": watch, "User-Agent": ua,
        "Cookie": cookieHdr()}});
    let gate = r3.headers.get("location") || "";
    if (!gate) {
      try { gate = (await r3.json()).url || ""; } catch (e) {}
    }
    if (!gate) return Response.json({host: null,
      error: "no gate", gate_status: r3.status});
    if (gate.startsWith("/")) gate = base + gate;
    const r4 = await fetch(gate, {redirect: "manual", headers: {
      "Referer": watch, "User-Agent": ua, "Cookie": cookieHdr()}});
    const host = r4.headers.get("location") || gate;
    return Response.json({host, quality});
  }
};
