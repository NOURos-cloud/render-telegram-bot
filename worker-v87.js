// =====================================================================
// SECTION INDEX (reengineering candidate, isolated — NOT published;
// live is v81 igtest and diverges from this v80 base: rebase onto
// live before any publish, never publish this file as-is).
//   1 Constants + Telegram API helper        6 TikTok resolvers/dims
//   2 IG resolvers (FROZEN ready-link)       7 Race/cache/gate/forward
//   3 IG photo (complete, ordered, cap 20)   8 Multipart stream/tunnel
//   4 Facebook + X resolvers                 9 YouTube delivery
//   5 YouTube helper/Invidious/stream       10 Entrypoint/routing
// Frozen IG fast path is byte-identical to v80 (ig_diff_guard=0):
// no geo check, no extra wait/subrequest on ordinary reels; a
// gated-reel fallback may only run after the primary race fails
// and lives on Falix, not here. See REPORT.md.
// =====================================================================
// Edge fast-path for @Dmanager_app — deploy-ready, no token inside.
// Telegram webhook -> Worker (edge) -> private IG/FB only:
//   ack instantly -> race resolvers -> speculative sendVideo by direct
//   CDN URL (<=20MB Telegram cap) -> any miss/failure/non-member/group/
//   YT/anime/command forwarded to Falix unchanged. TikTok private
//   video via tikwm HD at edge (Falix WARP/tikwm was 8-13s).
// Secrets at deploy time only: BOT_TOKEN, WEBHOOK_SECRET (setup guard).
// Telegram->Worker auth secret is derived sha256(BOT_TOKEN +
// ":edge-webhook-v1") so the Falix supervisor can setWebhook itself
// from the one canonical EDGE_WEBHOOK flag; the legacy WEBHOOK_SECRET
// header value is still accepted during transition.
// Vars: FALIX_FORWARD_URL (default https://quadbot.falix.org/telegram/webhook)
// Falix forward auth: header X-Telegram-Bot-Api-Secret-Token must equal
// Falix _x_webhook_secret(): env WEBHOOK_SECRET there, else
// sha256(BOT_TOKEN + ":primary-handoff-b124") — derived here, no extra
// secret to sync. If Falix WEBHOOK_SECRET env is set, set FALIX_SECRET
// Worker secret to the same value.
// Quran/group/audio rules stay on Falix: groups are forwarded, never
// handled here. Force-join gate: membership checked in parallel with
// resolve; non-members are forwarded so Falix sends the join gate.

const WORKER_VERSION = "edge-v20261223-87-ytpair";
// Single kind->method map (2026-12-20): voice taps failed with
// Telegram "there is no video in the request" = multipart field
// named "voice" posted to sendVideo. The sendMultipartStream URL
// ternary was the line manual-diff publishing kept dropping, while
// tgMethod in deliverYt landed — so cached/URL sends looked right
// and only the streamed voice broke. One map used by BOTH paths +
// method logged on every send makes a dropped line visible in logs.
const TG_METHOD = {video: "sendVideo", audio: "sendAudio",
  voice: "sendVoice"};
// Publish-mismatch guard (2026-12-19): manual-diff publishes kept
// dropping the ytCobalt timeout raise, leaving live YT resolve at
// the old 6s while local said 15s and the version marker still
// advanced. Single named constant + root header + log field make
// the live value verifiable from outside before any Telegram test.
const YT_RESOLVE_TIMEOUT_MS = 15000;
const TT_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36";
const IG_RE = /instagram\.com\/(?:reel|reels|p|tv)\/([A-Za-z0-9_-]+)/;
// FB forms (live 2026-12-19: page videos/<slug>/<id> never entered
// the edge race — published regex lagged local). Numeric id forms:
// reel/<id>, <page>/videos/<slug>/<id>, <page>/videos/<id>,
// groups/<gid>/videos/<id>, watch?v=<id>, video.php?v=<id>.
// Share forms carry no numeric id: share/v|r/<code>, fb.watch/<code>
// (cache key uses the code; resolvers use the original URL).
const FB_RE = /facebook\.com\/(?:[^/?#\s]+\/){0,2}?(?:reel|videos?)\/(?:[^/?#\s]+\/)?(\d{6,})|facebook\.com\/(?:watch\/?|video\.php)\?[^\s]*?v=(\d{6,})|facebook\.com\/share\/[vr]\/([A-Za-z0-9_-]{6,})|fb\.watch\/([A-Za-z0-9_-]{6,})/;
const YT_RE = /(?:(?:music\.)?youtube\.com\/(?:watch\?[^\s]*?v=|shorts\/|live\/|embed\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/;
const TT_RE = /(?:tiktok\.com\/(?:@[^/]+\/)?video\/(\d+)|(?:vt|vm)\.tiktok\.com\/[A-Za-z0-9]+)/;
const GATE_CHANNEL = "@oh0on";
const X_RE = /(?:x|twitter)\.com\/[^/]+\/status\/(\d+)/;

async function tg(env, method, body, timeoutMs = 0) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST", headers: {"content-type": "application/json"},
    body: JSON.stringify(body),
    ...(timeoutMs ? {signal: AbortSignal.timeout(timeoutMs)} : {}),
  });
  return r.json().catch(() => ({ok: false}));
}

// ====================================================================
// 2. IG RESOLVERS — FROZEN ready-link baseline, do not edit
// ====================================================================
function normHost(u) {
  try {
    const x = new URL(u);
    if (/^(scontent|video)-/.test(x.hostname) && x.hostname.endsWith("cdninstagram.com"))
      x.hostname = "scontent.cdninstagram.com";
    return x.toString();
  } catch { return u; }
}

const IG_UA = "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)";
// kk: 302 to fbcdn/cdninstagram. .jpg = thumbnail, reject. If kk now
// redirects to an "Open in App" page it simply never matches -> null.
async function kk(code) {
  const r = await fetch(`https://kkinstagram.com/reel/${code}/`, {headers: {"user-agent": IG_UA}, redirect: "manual", signal: AbortSignal.timeout(2000)});
  const loc = r.headers.get("location") || "";
  if (!loc || /\.jpg(\?|$)/i.test(loc)) return null;
  if (!/\.mp4(\?|$)/i.test(loc) && !loc.includes("/v/t2/") && !loc.includes("/o1/v/")) return null;
  return normHost(loc);
}

// og: page carries og:video proxy; one no-follow hop unwraps to direct CDN.
async function og(code) {
  const r = await fetch(`https://oginstagram.com/reel/${code}/`, {headers: {"user-agent": IG_UA}, signal: AbortSignal.timeout(2000)});
  const html = await r.text();
  const m = html.match(/property="og:video(?::url)?"\s+content="([^"]+)"/);
  if (!m) return null;
  const proxy = m[1].replace(/&amp;/g, "&");
  const hop = await fetch(proxy, {redirect: "manual", signal: AbortSignal.timeout(1500)}).catch(() => null);
  const loc = hop && hop.headers.get("location");
  const out = loc || proxy;
  if (/\.(jpg|jpeg|png|webp)(\?|$)/i.test(out)) return null; // v76: reel never thumbnail
  return normHost(out);
}

// uu: InstaFix mirror, og:video proxy path; Telegram fetches the
// proxy directly (ready-link), no unwrap hop. Raced with kk/og:
// measured 2026-12-20 kk 404/1.13s, og 2.06s, uu 1.87s — first
// ready-link wins, frozen IG method unchanged.
async function uu(code) {
  const r = await fetch(`https://uuinstagram.com/reel/${code}/`,
    {headers: {"user-agent": IG_UA}, signal: AbortSignal.timeout(2000)});
  const html = await r.text();
  const m = html.match(/property="og:video(?::url)?"\s+content="([^"]+)"/);
  if (!m) return null;
  const u = m[1].replace(/&amp;/g, "&");
  if (/\.(jpg|jpeg|png|webp)(\?|$)/i.test(u)) return null; // v76
  return u.startsWith("/") ? "https://uuinstagram.com" + u : normHost(u);
}

// ee/zz/to: extra InstaFix mirrors raced with kk/og/uu — kk 404s
// and og/uu degraded to ~2s (2026-12-20), so first ready-link
// among six wins. Same og:video parse / 302-mp4 shape as kk/uu.
async function igMirror(host, code) {
  const r = await fetch(`https://${host}.com/reel/${code}/`,
    {headers: {"user-agent": IG_UA}, redirect: "manual", signal: AbortSignal.timeout(2000)});
  const loc = r.headers.get("location") || "";
  if (/\.mp4(\?|$)/i.test(loc) || loc.includes("/v/t2/") || loc.includes("/o1/v/"))
    return normHost(loc);
  if (r.status !== 200) return null;
  const html = await r.text();
  const m = html.match(/property="og:video(?::url)?"\s+content="([^"]+)"/);
  if (!m) return null;
  const u = m[1].replace(/&amp;/g, "&");
  if (/\.(jpg|jpeg|png|webp)(\?|$)/i.test(u)) return null; // v76
  return u.startsWith("/") ? `https://${host}.com` + u : normHost(u);
}

// embed: direct instagram embed page, video_url = direct CDN.
// Additive racer only (2026-12-22: mirrors 403 without Discord UA,
// kk dead -> kkclip; embed measured 0.7-1.35s sandbox).
async function igEmbed(code) {
  const r = await fetch(`https://www.instagram.com/reel/${code}/embed/captioned/`,
    {headers: {"user-agent": IG_UA}, signal: AbortSignal.timeout(2000)});
  if (!r.ok) return null;
  const html = await r.text();
  const m = html.match(/video_url\\?":\\?"([^"]+)"/);
  if (!m) return null;
  // v77: embed video_url is multiply-escaped (\\\\/ separators);
  // single-pass unescape left backslashes in the URL, so the direct
  // CDN candidate was malformed and slow mirror proxies always won.
  let u = m[1];
  for (let i = 0; i < 4; i++) {
    const v = u.replace(/\\\\\//g, "/").replace(/\\\//g, "/")
      .replace(/\\u0026/g, "&").replace(/\\u00253D/g, "=")
      .replace(/\\u003D/g, "=").replace(/\\=/g, "=");
    if (v === u) break;
    u = v;
  }
  u = u.replace(/\\+$/, "");
  if (/\.(jpg|jpeg|png|webp)(\?|$)/i.test(u)) return null;
  return normHost(u);
}

// ====================================================================
// 3. IG PHOTO — complete ordered set, uploaded quality, cap 20
// ====================================================================
// IG photo posts (v67, additive, /p/ only): GraphQL persisted query,
// no cookies. Returns widest uploaded rendition per photo (as-is,
// no upscale/re-encode), carousel order preserved. Reel/video path
// above is frozen and untouched; this only runs when video race
// found nothing for a /p/ link.
function igPhotoSet(payload) {
  const out = [], seen = new Set();
  let expected = 0;
  const pick = (node) => {
    const cands = node && node.image_versions2 && node.image_versions2.candidates;
    if (!Array.isArray(cands) || !cands.length) return;
    const best = [...cands].filter((c) => c && c.url && !/[?&]stp=c\d+\.\d+\.\d+\.\d+a?_/.test(c.url))
      .sort((a, b) => (b.width || 0) - (a.width || 0))[0];
    if (!best) return;
    const u = normHost(best.url.replace(/\\u0026/g, "&"));
    if (!seen.has(u)) { seen.add(u); out.push(u); }
  };
  const walk = (x, depth) => {
    if (!x || typeof x !== "object" || depth > 12 || out.length >= 20) return;
    if (Array.isArray(x.carousel_media)) {
      expected = Math.max(expected, Math.min(20, x.carousel_media.length));
      x.carousel_media.forEach(pick);
    } else if (x.image_versions2 && !x.video_versions) {
      expected = Math.max(expected, 1); pick(x);
    }
    for (const v of Object.values(x)) walk(v, depth + 1);
  };
  walk(payload, 0);
  const urls = out.slice(0, 20);
  // Complete only when every expected item produced a full URL.
  // A lone og/helper URL has no expected count and must never win
  // over a carousel (screen 2026-12-23: ~10 photos -> first only).
  return {urls, expected, complete: expected > 0 && urls.length >= expected};
}
function igPhotoUrls(payload) { return igPhotoSet(payload).urls; }
function igPhotoClean(urls) {
  const out = [], seen = new Set();
  for (const u of urls || []) {
    if (typeof u !== "string") continue;
    if (/[?&]stp=c\d+\.\d+\.\d+\.\d+a?_/.test(u)) continue;
    let host = "";
    try { host = new URL(u).hostname; } catch { continue; }
    if (!/(^|\.)(cdninstagram\.com|fbcdn\.net)$/.test(host)) continue;
    const n = normHost(u);
    if (!seen.has(n)) { seen.add(n); out.push(n); }
    if (out.length >= 20) break;
  }
  return out;
}
async function igPhoto(code, env) {
  const body = new URLSearchParams({fb_api_caller_class: "RelayModern", server_timestamps: "true", variables: JSON.stringify({shortcode: code, __relay_internal__pv__PolarisAIGMMediaWebLabelEnabledrelayprovider: false}), doc_id: "27128499623469141"});
  const gql = (async () => {
    const r = await fetch("https://www.instagram.com/api/graphql", {method: "POST", headers: {"x-ig-app-id": "936619743392459", "x-requested-with": "XMLHttpRequest", "x-asbd-id": "129477", referer: `https://www.instagram.com/p/${code}/`, origin: "https://www.instagram.com", "content-type": "application/x-www-form-urlencoded", "user-agent": TT_UA}, body, signal: AbortSignal.timeout(1800)}).catch(() => null);
    if (!r || !r.ok) return null;
    const set = igPhotoSet(await r.json().catch(() => null));
    return set.complete ? set.urls : null;
  })();
  const helper = (async () => {
    if (!env || !env.COBALT_URL) return null;
    try {
      const hr = await fetch(env.COBALT_URL.replace(/\/+$/, "") + "/ig-photo", {method: "POST", headers: {"content-type": "application/json", authorization: "Api-Key " + (env.COBALT_KEY || "")}, body: JSON.stringify({code}), signal: AbortSignal.timeout(900)});
      const hj = await hr.json().catch(() => null);
      const urls = igPhotoClean(hj && hj.urls);
      // Helper has no expected-count proof and an og fallback:
      // a single URL is unproven (could be carousel cover) -> Falix.
      return urls.length >= 2 ? urls : null;
    } catch { return null; }
  })();
  const embed = (async () => {
    try {
      const r = await fetch(`https://www.instagram.com/p/${code}/embed/captioned/`, {headers: {"user-agent": TT_UA}, signal: AbortSignal.timeout(2200)});
      if (!r.ok) return null;
      const html = await r.text(); const out = [];
      // v72: embed carries double-escaped contextJSON ->
      // gql_data.shortcode_media.edge_sidecar_to_children; each node
      // display_resources widest = uploaded rendition as-is.
      let clean = html, prev;
      do { prev = clean; clean = clean.replace(/\\"/g, '"').replace(/\\\//g, "/").replace(/\\\\/g, "\\"); } while (clean !== prev);
      const mi = clean.indexOf('"shortcode_media"');
      if (mi >= 0) {
        const side = clean.indexOf('"edge_sidecar_to_children"', mi);
        const scope = side > 0 ? clean.slice(side) : clean.slice(mi);
        for (const block of scope.matchAll(/"display_resources":\[([^\]]*)\]/g)) {
          const cands = [...block[1].matchAll(/"src":"([^"]+)","config_width":(\d+)/g)]
            .map((m) => ({w: Number(m[2]), u: m[1].replace(/\\u0026/g, "&")}));
          if (cands.length) { const u = normHost(cands.sort((a,b) => b.w-a.w)[0].u); if (!out.includes(u)) out.push(u); }
          if (out.length >= 20) break;
        }
        if (!out.length) { const m = scope.match(/"display_url":"([^"]+)"/); if (m) out.push(normHost(m[1].replace(/\\u0026/g, "&"))); }
      }
      // og:image alone is never proof of a complete set: forward
      // to Falix embed instead of sending a cover/cropped single.
      const cleanUrls = igPhotoClean(out);
      return cleanUrls.length ? cleanUrls : null;
    } catch { return null; }
  })();
  // v73: only a non-empty result may win. A fast null from
  // GraphQL/helper must never beat a slower embed (v72 failed in
  // ~2s this way: preferredP null won the race, then embed got
  // only +1s). Prefer GraphQL/helper; if embed lands first, give
  // preferred a short grace, then deliver embed.
  const preferredP = Promise.race([
    gql.then((urls) => urls || new Promise(() => {})),
    helper.then((urls) => urls || new Promise(() => {})),
    Promise.allSettled([gql, helper]).then(() => null),
  ]);
  const deadline = new Promise((r) => setTimeout(() => r({timeout: true}), 1500));
  const first = await Promise.race([
    preferredP.then((urls) => urls ? {preferredUrls: urls} : new Promise(() => {})),
    embed.then((urls) => urls ? {embedUrls: urls} : new Promise(() => {})),
    Promise.allSettled([preferredP, embed]).then(() => ({allNull: true})),
    deadline,
  ]);
  if (first.preferredUrls) {
    // v80: preferred 1 must not beat embed carousel-all.
    const emb = await Promise.race([embed, new Promise((r) => setTimeout(() => r(null), 350))]);
    return emb && emb.length > first.preferredUrls.length ? emb : first.preferredUrls;
  }
  if (first.embedUrls) {
    const preferred = await Promise.race([preferredP, new Promise((r) => setTimeout(() => r(null), 350))]);
    return preferred && preferred.length >= first.embedUrls.length ? preferred : first.embedUrls;
  }
  if (first.timeout) {
    // Last chance: embed may land just past the cap.
    return await Promise.race([embed, new Promise((r) => setTimeout(() => r(null), 200))]);
  }
  return null;
}

// ====================================================================
// 4. FACEBOOK + X RESOLVERS (X photo sets forward to Falix)
// ====================================================================
// FB embed plugin: hd_src is direct fbcdn tied to exact video id.
async function fbEmbedOne(href) {
  const u = "https://www.facebook.com/plugins/video.php?href=" +
    encodeURIComponent(href) + "&show_text=false";
  const r = await fetch(u, {headers: {"user-agent": "Mozilla/5.0"},
    signal: AbortSignal.timeout(3000)});
  const html = await r.text();
  const m = html.match(/"hd_src":"([^"]+)"/) || html.match(/"sd_src":"([^"]+)"/);
  logEvent("fastpath_fb_embed", {status: r.status, bytes: html.length,
    hd: html.includes('"hd_src"'), ok: !!m});
  return m ? JSON.parse(`"${m[1]}"`) : null;
}
async function fbEmbed(id, orig) {
  const numeric = /^\d+$/.test(id || "");
  if (!orig && !numeric) return null; // empty race would burn 3200ms
  return firstSendable([
    ...(orig ? [fbEmbedOne(orig)] : []),
    ...(numeric ? [
      fbEmbedOne(`https://www.facebook.com/reel/${id}`),
      fbEmbedOne(`https://www.facebook.com/watch/?v=${id}`),
      fbEmbedOne(`https://www.facebook.com/videos/${id}/`)] : [])], 3200);
}

// FB siputzx: downloads[] HD entry only (never harvest arbitrary payload
// URLs — that class produced a wrong-video delivery on Falix b168).
async function fbSiputzxOne(target) {
  const r = await fetch("https://api.siputzx.my.id/api/d/facebook?url=" +
    encodeURIComponent(target), {signal: AbortSignal.timeout(3000)});
  const j = await r.json().catch(() => null);
  logEvent("fastpath_fb_siputzx", {status: r.status, ok: r.ok,
    downloads: ((j && j.data && j.data.downloads) || []).length});
  if (!r.ok) return null;
  const dl = (j && j.data && j.data.downloads) || [];
  const sorted = dl.filter((x) => x && x.url).sort((a, b) =>
    (String(b.quality).includes("720") ? 1 : 0) -
    (String(a.quality).includes("720") ? 1 : 0));
  return sorted.length ? sorted[0].url : null;
}
async function fbSiputzx(id, orig) {
  const numeric = /^\d+$/.test(id || "");
  if (!orig && !numeric) return null; // empty race would burn 3200ms
  return firstSendable([
    ...(orig ? [fbSiputzxOne(orig)] : []),
    ...(numeric ? [
      fbSiputzxOne(`https://www.facebook.com/reel/${id}`),
      fbSiputzxOne(`https://www.facebook.com/watch/?v=${id}`)] : [])], 3200);
}


// X via FxTwitter (sandbox 2026-12-19: 0.9-1.5s, mp4 cross-IP
// fetchable, ready-link send like IG). Non-browser UA mandatory:
// browser UA gets Cloudflare challenge 403. Top videos[0].url is
// 1080p with lying dims; pick formats[] mp4, dims parsed from URL,
// short side <=720, max bitrate. Exact status id check.
async function fxTwitter(id) {
  const r = await fetch(`https://api.fxtwitter.com/i/status/${id}`, {
    headers: {"user-agent": "curl/8.5.0", accept: "application/json"},
    signal: AbortSignal.timeout(4000)});
  if (!r.ok) return null;
  const j = await r.json().catch(() => null);
  const t = j && j.tweet;
  if (!t || String(t.id) !== String(id)) return null;
  const vids = (t.media && t.media.videos) || [];
  let best = null;
  for (const v of vids) for (const f of (v.formats || [])) {
    if (!f || f.container !== "mp4" || !f.url) continue;
    const dm = f.url.match(/\/(\d+)x(\d+)\//);
    if (!dm) continue;
    const short = Math.min(+dm[1], +dm[2]);
    if (short > 720) continue;
    const cand = {url: f.url, short, bitrate: Number(f.bitrate || 0)};
    if (!best || cand.short > best.short ||
        (cand.short === best.short && cand.bitrate > best.bitrate)) best = cand;
  }
  return best ? best.url : null;
}


// X fallback vxTwitter: single media URL, accept only if dims in
// URL show short side <=720 (quality cap); fx remains primary.
async function vxTwitter(id) {
  const r = await fetch(`https://api.vxtwitter.com/i/status/${id}`, {
    headers: {"user-agent": "curl/8.5.0", accept: "application/json"},
    signal: AbortSignal.timeout(4000)});
  if (!r.ok) return null;
  const j = await r.json().catch(() => null);
  if (!j || String(j.conversationID) !== String(id)) return null;
  for (const m of (j.media_extended || [])) {
    if (!m || m.type !== "video" || !m.url) continue;
    const dm = m.url.match(/\/(\d+)x(\d+)\//);
    if (dm && Math.min(+dm[1], +dm[2]) <= 720) return m.url;
  }
  return null;
}

// YouTube <=9s (نور 2026-12-19): no muxed formatStreams exists
// (sandbox: chocolatemoo adaptive-only, resolve alone 2-9s) and
// Falix download+merge+upload on 0.25vCPU cannot fit 9s. Only
// mux-while-streaming fits: own Cobalt tunnel (ffmpeg mux on
// Cobalt host) -> edge streams tunnel body straight into Telegram
// multipart, all transfers concurrent, no Falix, no store-then-send.
// Needs Worker secrets COBALT_URL (+COBALT_KEY if instance auths);
// unset -> YT passthrough to Falix exactly as before.
// Default is the YT timeout on purpose: if a manual publish drops
// the ytCobalt argument again, YT still gets 15s instead of
// silently falling back to 6s. FB passes its own 6s explicitly.
// v54 ytauth (2026-12-21 POST-stream 403 vs resolve 200): auth
// headers were built inline in 3 places, so a manual-diff publish
// could drop/mangle ONE copy (stream) while resolve kept working.
// ONE builder for every helper POST + redundant spellings the
// helper accepts (Authorization Api-Key AND X-Relay-Secret), key
// trimmed (pasted-secret newline breaks compare_digest). Logs
// carry auth_present/key_len only, never the value.
// ====================================================================
// 5. YOUTUBE — helper (Cobalt-style), Invidious edge, stream
// ====================================================================
function helperHeaders(env, accept) {
  const headers = {"accept": accept,
    "content-type": "application/json"};
  const key = String(env.COBALT_KEY || "").trim();
  if (key) {
    headers.authorization = "Api-Key " + key;
    headers["x-relay-secret"] = key;
  }
  return headers;
}
async function cobaltResolve(env, srcUrl, extra = {},
    timeoutMs = YT_RESOLVE_TIMEOUT_MS) {
  if (!env.COBALT_URL) return null;
  const headers = helperHeaders(env, "application/json");
  const r = await fetch(env.COBALT_URL.replace(/\/+$/, "") + "/", {
    method: "POST", headers,
    body: JSON.stringify({url: srcUrl,
      videoQuality: "720", youtubeVideoCodec: "h264",
      youtubeVideoContainer: "mp4", filenameStyle: "basic", ...extra}),
    signal: AbortSignal.timeout(timeoutMs)});
  const j = await r.json().catch(() => null);
  logEvent("fastpath_yt_cobalt", {status: r.status, ok: r.ok,
    timeout_ms: timeoutMs,
    cobalt_status: j && j.status,
    helper_mode: (j && j.mode) || "",
    code: safeSnippet(j && j.error && j.error.code)});
  // v44 cand contract (2026-12-20 clear-fail 6s, no tunnel):
  // helper tunnel reply carried NO ready field and edge keyed
  // solely on status/ready, so any shape drift (status spelling,
  // ready:true on a tunnel, size as string) silently became a
  // clear refusal or a Telegram URL-fetch of the tunnel. Now:
  // any reply with a URL is a candidate; a /tunnel/ URL can
  // NEVER be ready-link whatever ready says; ready-link only
  // for explicit ready:true direct (redirect) URLs. No URL =
  // errorCode always non-empty so the refusal is diagnosable.
  const isTunnel = !!(j && j.url && String(j.url).includes("/tunnel/"));
  if (!r.ok || !j || !j.url)
    return {errorCode: (j && j.error && j.error.code) ||
      ("error.api.helper.http_" + r.status)};
  const cand = {url: j.url, size: Number(j.size)||0,
    src: "cobalt:" + (j.status || (isTunnel ? "tunnel" : "redirect")),
    duration: Number(j.duration)||0, width: Number(j.width)||0,
    height: Number(j.height)||0, filename: j.filename || "",
    title: j.title || "", performer: j.performer || "",
    mode: j.mode || "", ext: j.ext || "", thumbnail: j.thumbnail || "",
    ready: j.ready === true && !isTunnel && j.status !== "tunnel",
    hsrc: j.src || ""};
  logEvent("fastpath_yt_cand", {ready: cand.ready, size: cand.size,
    mode: cand.mode, src: cand.src, tunnel: isTunnel});
  return cand;
}

async function ytCobalt(env, id, mode = "video") {
  const cand = await cobaltResolve(env, "https://www.youtube.com/watch?v=" + id,
    mode === "audio" ? {downloadMode: "audio", audioFormat: "m4a"}
      // Voice: send EVERY spelling (mode + Cobalt-style ogg) so a
      // manual-publish drop of one field cannot silently route
      // بصمة to m4a, which sendVoice rejects (failed 2026-12-19).
      : mode === "voice" ? {mode: "voice", downloadMode: "audio",
          audioFormat: "ogg"} : {},
    YT_RESOLVE_TIMEOUT_MS); // extract+invidious fallback exceeds 6s
  // v28 black-screen: helper may omit thumbnail; mqdefault is
  // exactly 320x180 JPEG (Telegram thumbnail contract).
  if (cand && mode === "video" && !cand.thumbnail)
    cand.thumbnail = `https://i.ytimg.com/vi/${id}/mqdefault.jpg`;
  return cand;
}

// v63 invedge (2026-12-21): Botkeep egress burned + WARP read
// timeouts; Cloudflare egress is a different IP class, so race
// Invidious APIs at the edge first. Edge has no ffmpeg, so ONLY
// muxed formatStreams count for video: adaptiveFormats best is
// vp9/av01 video-only (no audio, Telegram-unplayable/black) —
// picking it was the vp9 trap. Size: clen is often absent on
// muxed formats; estimate bitrate*duration/8 instead of 0
// (size 0 defeated every cap/ready check downstream).
const INV_BASES = ["https://yt.chocolatemoo53.com",
  "https://inv.nadeko.net", "https://invidious.tiekoetter.com",
  "https://invidious.nerdvpn.de"];
// v87 ytpair pure routing helpers (unit-tested by extraction).
// Shorts/live take deliverYt directly (invEdge pair -> helper,
// login/too_big/no-cand -> Falix pair); normal videos keep the
// pre-choice metadata card and fetch no media before the tap.
function isYtShortOrLive(text) {
  return /youtube\.com\/(?:shorts|live)\//.test(String(text || ""));
}
function ytOversizePair(cand) {
  return !!(cand && cand.pair &&
    (cand.pair.oversize || Number(cand.size || 0) > 49 * 1024 * 1024));
}
// Falix pair is the fallback for every no-candidate outcome once
// continuation does not own the job: login, too_big, plain
// no-cand, or a preparing poll whose continuation failed.
function ytPairFallback(continued, cand) {
  return !continued && !cand;
}
function ytPollDelayMs(attempt) {
  return attempt <= 0 ? 2000 : attempt === 1 ? 3000 : 5000;
}
// Audio file name = video title (نور rule), sanitized for the
// multipart filename field; Arabic/unicode titles are kept.
function ytAudioFilename(title) {
  const clean = String(title || "")
    .replace(/[\u0000-\u001f\u007f"\\/:*?<>|]+/g, " ")
    .replace(/\s+/g, " ").trim().replace(/[. ]+$/, "")
    .slice(0, 120).trim().replace(/[. ]+$/, "");
  return clean ? clean + ".m4a" : "audio.m4a";
}
function ytChoiceCaption(meta) {
  const title = String((meta && meta.title) || "").trim().slice(0, 300);
  const author = String((meta && meta.author) || "").trim().slice(0, 100);
  const head = [title, author ? "👤 " + author : ""]
    .filter(Boolean).join("\n");
  return (head ? head + "\n\n" : "") + "محتاجه إيه؟";
}
// Metadata card source: oEmbed only (title/author/thumbnail),
// raced against the member check with a hard 1500ms cap. This is
// NOT a media fetch — nothing is resolved/materialized pre-choice.
async function ytOEmbed(id) {
  try {
    const r = await fetch("https://www.youtube.com/oembed?url=" +
      encodeURIComponent("https://www.youtube.com/watch?v=" + id) +
      "&format=json", {headers: {"user-agent": TT_UA,
        accept: "application/json"},
        signal: AbortSignal.timeout(1500)});
    if (!r.ok) return null;
    const j = await r.json().catch(() => null);
    if (!j || !j.title) return null;
    const thumb = String(j.thumbnail_url || "");
    return {title: String(j.title), author: String(j.author_name || ""),
      thumbnail: /^https:\/\//.test(thumb) ? thumb
        : `https://i.ytimg.com/vi/${id}/mqdefault.jpg`};
  } catch { return null; }
}
function invHeight(f) {
  const m = String(f.qualityLabel || f.resolution || "")
    .match(/(\d+)p/) || String(f.resolution || "").match(/x(\d+)/);
  return m ? Number(m[1]) : 0;
}
function invSize(f, dur) {
  const clen = Number(f.clen || f.contentLength || 0);
  if (clen > 0) return clen;
  const br = Number(f.bitrate || 0); // bps in Invidious API
  return (br > 0 && dur > 0) ? Math.round(br * dur / 8) : 0;
}
/** Original-audio preference: default/original > non-dubbed > itag 140.
 * @param {object} f adaptive audio format @returns {number} */
function invAudioRank(f) {
  const tr = f.audioTrack || {};
  const name = String(tr.displayName || "").toLowerCase();
  return ((tr.audioIsDefault || name.includes("original")) ? 4 : 0) +
    (name.includes("dubbed") ? 0 : 2) +
    (String(f.itag) === "140" ? 1 : 0);
}
function invPick(d, mode) {
  if (!d || d.error) return null;
  const dur = Number(d.lengthSeconds || 0);
  if (mode === "voice") return null; // needs ogg conversion: helper
  if (mode === "audio") {
    const af = (d.adaptiveFormats || []).filter((f) =>
      String(f.type || "").startsWith("audio/mp4"));
    if (!af.length) return null;
    const rank = invAudioRank;
    const a = af.sort((x, y) => rank(y) - rank(x) ||
      Number(y.bitrate || 0) - Number(x.bitrate || 0))[0];
    const size = invSize(a, dur);
    if (size > 49 * 1024 * 1024) return {tooBig: true};
    return {f: a, size, dur, width: 0, height: 0, ext: "m4a"};
  }
  const muxed = (d.formatStreams || []).filter((f) => {
    const t = String(f.type || "").toLowerCase();
    return t.startsWith("video/mp4") && t.includes("avc") &&
      !/vp0?9|av01|webm/.test(t) && invHeight(f) > 0 &&
      invHeight(f) <= 720;
  });
  if (!muxed.length) {
    // v64 root fix: this Short (and many videos) has
    // formatStreams=[]; only adaptiveFormats exist. Edge has no
    // ffmpeg, so return the avc+audio PAIR for helper mux instead
    // of no_format -> burned-helper fallback.
    const af = d.adaptiveFormats || [];
    const avcs = af.filter((f) => {
      const t = String(f.type || "").toLowerCase();
      return t.startsWith("video/mp4") && t.includes("avc") &&
        invHeight(f) > 0 && invHeight(f) <= 720;
    });
    const auds = af.filter((f) =>
      String(f.type || "").startsWith("audio/mp4"));
    if (!avcs.length || !auds.length) return null;
    const target = Math.min(720, Math.max(...avcs.map(invHeight)));
    const v = avcs.filter((f) => invHeight(f) === target)
      .sort((x, y) => Number(y.bitrate || 0) -
        Number(x.bitrate || 0))[0];
    const rank = invAudioRank;
    const a = auds.sort((x, y) => rank(y) - rank(x) ||
      Number(y.bitrate || 0) - Number(x.bitrate || 0))[0];
    const vSize = invSize(v, dur), aSize = invSize(a, dur);
    const size = vSize + aSize;
    return {pair: true, v, a, vSize, aSize, size, dur, ext: "mp4",
      oversize: size > 49 * 1024 * 1024,
      width: Math.round(target * 16 / 9), height: target};
  }
  const target = Math.min(720,
    Math.max(...muxed.map(invHeight)));
  // Highest height that fits 49MB; target first, step down only
  // on size (720 cap AND floor unless source/size forces lower).
  const heights = [...new Set(muxed.map(invHeight))]
    .filter((h) => h <= target).sort((a, b) => b - a);
  for (const h of heights) {
    const v = muxed.filter((f) => invHeight(f) === h)
      .sort((x, y) => Number(y.bitrate || 0) -
        Number(x.bitrate || 0))[0];
    const size = invSize(v, dur);
    if (size && size > 49 * 1024 * 1024) continue;
    const dim = String(v.resolution || "").match(/(\d+)x(\d+)/);
    return {f: v, size, dur, ext: "mp4",
      width: dim ? Number(dim[1]) : 0,
      height: dim ? Number(dim[2]) : h};
  }
  return {tooBig: true};
}

// v66 diag: proves whether Cloudflare egress itself is 403 at
// Invidious (sandbox 200 / Botkeep 403 / edge unknown, pair never
// reached helper 2026-12-21). Statuses/counts only, no URLs.
async function invDiag(id) {
  const out = [];
  for (const base of INV_BASES) {
    const t = Date.now();
    try {
      const r = await fetch(`${base}/api/v1/videos/${id}`, {
        headers: {"user-agent": TT_UA, accept: "application/json"},
        signal: AbortSignal.timeout(6000)});
      let mux = -1, adapt = -1;
      if (r.ok) { const d = await r.json().catch(() => null);
        mux = ((d && d.formatStreams) || []).length;
        adapt = ((d && d.adaptiveFormats) || []).length; }
      out.push({host: new URL(base).host, status: r.status,
        ms: Date.now() - t, mux, adapt});
    } catch (e) { out.push({host: new URL(base).host,
      error: String(e && e.name || e), ms: Date.now() - t}); }
  }
  return out;
}
async function ytInvidiousEdge(id, mode = "video") {
  if (mode === "voice") return null;
  const one = async (base) => {
    const r = await fetch(`${base}/api/v1/videos/${id}`, {
      headers: {"user-agent": TT_UA, accept: "application/json",
        "accept-language": "en-US,en;q=0.9"},
      signal: AbortSignal.timeout(3000)}); // v87: 4000->3000 (<=10s bar)
    if (!r.ok) throw new Error("http_" + r.status);
    const d = await r.json().catch(() => null);
    const pick = invPick(d, mode);
    if (!pick) throw new Error("no_format:muxed=" +
      ((d && d.formatStreams) || []).length + ",adaptive=" +
      ((d && d.adaptiveFormats) || []).length);
    if (pick.tooBig) return {errorCode: "error.api.youtube.too_big"};
    if (pick.pair) {
      const lv = `${base}/latest_version?id=${id}` +
        `&itag=${pick.v.itag}&local=true`;
      const la = `${base}/latest_version?id=${id}` +
        `&itag=${pick.a.itag}&local=true`;
      return {url: "", size: pick.size, src: "inv-edge-pair",
        ready: false, _dl: null, duration: pick.dur,
        width: pick.width, height: pick.height, filename: "",
        title: d.title || "", performer: d.author || "",
        mode, ext: "mp4",
        thumbnail: `https://i.ytimg.com/vi/${id}/mqdefault.jpg`,
        pair: {v_url: pick.v.url || lv, a_url: pick.a.url || la,
          v_fb: lv, a_fb: la, v_size: pick.vSize,
          a_size: pick.aSize, height: pick.height,
          width: pick.width, duration: pick.dur,
          title: d.title || "", author: d.author || "",
          acodec: "mp4a", oversize: !!pick.oversize}};
    }
    // local=true: companion proxy streams cross-IP; the raw
    // googlevideo URL is bound to the instance's egress.
    return {url: `${base}/latest_version?id=${id}` +
        `&itag=${pick.f.itag}&local=true`,
      size: pick.size, src: "inv-edge", ready: false, _dl: null,
      duration: pick.dur, width: pick.width, height: pick.height,
      filename: mode === "audio" ? ytAudioFilename(d.title) : "",
      title: d.title || "", performer: d.author || "",
      mode, ext: pick.ext,
      thumbnail: mode === "video"
        ? `https://i.ytimg.com/vi/${id}/mqdefault.jpg` : ""};
  };
  const reasons = [];
  try {
    const cand = await Promise.any(INV_BASES.map((base) =>
      one(base).catch((e) => {
        reasons.push(new URL(base).host + ":" +
          String(e && e.message || e).slice(0, 60));
        throw e;
      })));
    logEvent("fastpath_yt_invedge", {mode, ok: !cand.errorCode,
      src: cand.src || "", size: cand.size || 0,
      error_code: cand.errorCode || ""});
    return cand;
  } catch (e) {
    logEvent("fastpath_yt_invedge", {mode, ok: false,
      error: "all_bases_failed", reasons: reasons.join("|")});
    return null; // caller falls back to helper ytStream
  }
}

// v53 ytpost RADICAL (2026-12-21): Botkeep tunnel GET died 520
// in 55ms repeatedly, tunnel never entered helper, while POST /
// resolve on the SAME host/method answered 200 in ~2.6s. Root
// class: the second hop (signed /tunnel/ GET through Botkeep
// ingress) is the broken stage, not resolve/download/mux.
// Redesign: ONE POST / with stream:true; helper resolves and
// streams the media in that same response (JSON only for
// ready-link/error). No tunnel URL, no token, no second hop,
// no cookies. Metadata rides X-YT-* headers; body pipes
// straight into Telegram multipart. 52x/429/502/503 before any
// byte reaches Telegram retry the POST (resolve is cached
// helper-side, so retry does not re-extract).
/** Helper ready-link reply -> candidate (one shape, was 2 copies).
 * @param {object} j helper JSON @param {string} id video id
 * @param {string} mode requested mode @returns {object} */
function ytReadyCand(j, id, mode) {
  return {url: j.url, size: Number(j.size) || 0,
    src: "ytpost-ready", duration: Number(j.duration) || 0,
    width: Number(j.width) || 0, height: Number(j.height) || 0,
    filename: j.filename || "", title: j.title || "",
    performer: j.performer || "", mode: j.mode || mode,
    ext: j.ext || "", ready: true, _dl: null,
    thumbnail: j.thumbnail ||
      (mode === "video"
        ? `https://i.ytimg.com/vi/${id}/mqdefault.jpg` : "")};
}
async function ytStream(env, id, mode = "video", invPair = null) {
  if (!env.COBALT_URL) return {errorCode: "error.api.helper.no_url"};
  const extra = mode === "audio"
    ? {downloadMode: "audio", audioFormat: "m4a"}
    : mode === "voice" ? {mode: "voice", downloadMode: "audio",
        audioFormat: "ogg"} : {};
  if (invPair) extra.inv_pair = invPair;
  // v60 ytcont: Cloudflare waitUntil is cancelled ~30s after the
  // webhook response; voice materialize headers alone took >27s
  // live, so delivery died mid-wait (ack orphan, logs lost, FN42
  // clear-fail with no edge log). Never wait on materialize in
  // this invocation: prepare:true starts/joins helper-side
  // detached materialize and answers at once; "preparing" ->
  // caller self-continues in a fresh invocation (fresh budget)
  // and polls again until the cached file is ready to upload.
  try {
    const pr = await fetch(env.COBALT_URL.replace(/\/+$/, "") + "/", {
      method: "POST", headers: helperHeaders(env, "application/json"),
      signal: AbortSignal.timeout(20000),
      body: JSON.stringify({url: "https://www.youtube.com/watch?v=" + id,
        videoQuality: "720", youtubeVideoCodec: "h264",
        youtubeVideoContainer: "mp4", filenameStyle: "basic",
        stream: true, prepare: true, ...extra})});
    const pj = await pr.json().catch(() => null);
    logEvent("fastpath_yt_prepare", {mode, status: pr.status,
      state: (pj && pj.status) || ""});
    if (pj && pj.status === "preparing")
      return {errorCode: "error.api.helper.preparing", slow: true};
    if (pj && pj.ready === true && pj.url &&
        !String(pj.url).includes("/tunnel/"))
      return ytReadyCand(pj, id, mode);
    if (pj && pj.error && pj.error.code &&
        /too_big|login/.test(pj.error.code))
      return {errorCode: pj.error.code};
    // ready-file (or old helper ignoring prepare): stream below.
  } catch (e) {
    logEvent("fastpath_yt_prepare_error", {mode,
      error: e && e.name ? e.name : "Error"});
    if (e && e.name === "TimeoutError")
      return {errorCode: "error.api.helper.preparing", slow: true};
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const ctl = new AbortController(); const _pt0 = Date.now();
    const t = setTimeout(() => ctl.abort(), 20000); // headers only; cached-file headers are instant, slow = continue
    let r;
    try {
      const headers = helperHeaders(env,
        "video/mp4,application/json");
      r = await fetch(env.COBALT_URL.replace(/\/+$/, "") + "/", {
        method: "POST", headers, signal: ctl.signal,
        body: JSON.stringify({url: "https://www.youtube.com/watch?v=" + id,
          videoQuality: "720", youtubeVideoCodec: "h264",
          youtubeVideoContainer: "mp4", filenameStyle: "basic",
          stream: true, ...extra})});
    } catch (e) {
      clearTimeout(t);
      logEvent("fastpath_yt_post_error", {attempt,
        error: e && e.name ? e.name : "Error"});
      if (e && e.name === "AbortError")
        return {errorCode: "error.api.helper.preparing", slow: true};
      if (attempt === 2) return {errorCode: "error.api.helper.post_fail"};
      await new Promise((res) => setTimeout(res, 1000 * (attempt + 1)));
      continue;
    }
    clearTimeout(t); // v55 ytabort: HEADERS ONLY. First byte 11.94s->BrokenPipe = a whole-body ~15s abort (resolve timeout reused live) killing stream at first byte. Never AbortSignal.timeout on stream POST; body bounded by 180s upload timeout only.
    const ctype = r.headers.get("content-type") || "";
    logEvent("fastpath_yt_post", {attempt, status: r.status, headers_ms: Date.now() - _pt0,
      type: ctype.slice(0, 40), mode,
      auth: !!String(env.COBALT_KEY || "").trim(),
      key_len: String(env.COBALT_KEY || "").trim().length});
    if (!r.ok || ctype.includes("application/json")) {
      const j = await r.json().catch(() => null);
      const code = (j && j.error && j.error.code) || "";
      const retryable = r.status === 429 || r.status === 502 ||
        r.status === 503 || (r.status >= 520 && r.status <= 524);
      if (retryable && attempt < 2 && !/too_big|login/.test(code)) {
        await new Promise((res) => setTimeout(res, 2000 * (attempt + 1)));
        continue;
      }
      if (j && j.url && j.ready === true && j.status !== "tunnel" &&
          !String(j.url).includes("/tunnel/")) {
        return ytReadyCand(j, id, mode);
      }
      return {errorCode: code || ("error.api.helper.http_" + r.status)};
    }
    const b64 = (s) => { try {
      return s ? decodeURIComponent(escape(atob(s))) : ""; }
      catch { return ""; } };
    const cand = {url: "post-stream:" + id, ready: false, _dl: r,
      src: "ytpost-stream", mode: r.headers.get("x-yt-mode") || mode,
      size: Number(r.headers.get("x-yt-size") || 0),
      duration: Number(r.headers.get("x-yt-duration") || 0),
      width: Number(r.headers.get("x-yt-width") || 0),
      height: Number(r.headers.get("x-yt-height") || 0),
      ext: r.headers.get("x-yt-ext") || "",
      title: b64(r.headers.get("x-yt-title-b64")),
      filename: b64(r.headers.get("x-yt-filename-b64")),
      performer: b64(r.headers.get("x-yt-performer-b64")),
      thumbnail: mode === "video"
        ? `https://i.ytimg.com/vi/${id}/mqdefault.jpg` : ""};
    logEvent("fastpath_yt_cand", {ready: false, size: cand.size,
      mode: cand.mode, src: cand.src, tunnel: false});
    return cand;
  }
  return {errorCode: "error.api.helper.post_fail"};
}

// FB via own Cobalt (facebook in its services list, live-checked
// 2026-12-19): embed returns no hd_src for page videos and
// siputzx 403s, so both old racers miss; cobalt tunnel streams
// from edge like TikTok/YT.
async function fbCobalt(env, orig, id) {
  return cobaltResolve(env, orig || ("https://www.facebook.com/watch/?v=" + id),
    {}, 6000); // FB race wait is 6.5s; keep its resolve bounded
}

// TikTok tikwm HD: measured 3.4-3.7s sandbox; edge egress avoids
// Falix WARP + 0.25vCPU contention. Exact id check prevents the
// wrong-video class; >19MB/photo/failure forwards to Falix.
// ====================================================================
// 6. TIKTOK — tikwm + direct page, dims from stream head
// ====================================================================
async function tikwm(text, hd = 1) {
  const m = text.match(/https?:\/\/[^\s]+/);
  if (!m) return null;
  const want = (text.match(/video\/(\d+)/) || [])[1];
  const r = await fetch("https://www.tikwm.com/api/?hd=" + hd + "&url=" +
    encodeURIComponent(m[0]), {signal: AbortSignal.timeout(3500)});
  if (!r.ok) return null;
  const j = await r.json().catch(() => null);
  const d = j && j.data;
  if (!d || (want && String(d.id) !== want)) return null;
  const size = Number(d.hd_size || d.size || 0);
  if (size > 49 * 1024 * 1024) return null;
  const url = d.hdplay || d.play || null; // hdplay=720p; play=SD (sandbox 2026-12-19)
  return url ? {url, size, src: "tikwm",
    duration: Number(d.duration || 0)} : null;
}

// TikTok direct page: __UNIVERSAL_DATA__ carries itemStruct.video
// bitrateInfo; measured 1.36s sandbox vs tikwm HD 3.4-3.7s (the
// 8s live total). Prefer h264 at <=720p short side (quality cap),
// exact id check; any wall/miss -> tikwm racer still running.
async function ttDirect(text, ua) {
  const m = text.match(/https?:\/\/[^\s]+/);
  if (!m) return null;
  const want = (text.match(/video\/(\d+)/) || [])[1];
  const r = await fetch(m[0], {
    headers: {"user-agent": ua || TT_UA},
    signal: AbortSignal.timeout(3500),
  });
  if (!r.ok || !r.body) return null;
  // Stream-read only until the rehydration script closes (page tail
  // is dead weight); cancel the rest instead of waiting full text().
  let html = "";
  const reader = r.body.getReader(), dec = new TextDecoder();
  for (;;) {
    const {done, value} = await reader.read();
    if (done) break;
    html += dec.decode(value, {stream: true});
    if (html.includes("__UNIVERSAL_DATA_FOR_REHYDRATION__") &&
        html.indexOf("</script>", html.indexOf("__UNIVERSAL_DATA_FOR_REHYDRATION__")) > 0) {
      reader.cancel().catch(() => null);
      break;
    }
    if (html.length > 1500000) { reader.cancel().catch(() => null); break; }
  }
  const sm = html.match(/<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>([\s\S]*?)<\/script>/);
  if (!sm) return null;
  let item = null;
  try {
    const j = JSON.parse(sm[1]);
    item = j && j.__DEFAULT_SCOPE__ && j.__DEFAULT_SCOPE__["webapp.video-detail"] &&
      j.__DEFAULT_SCOPE__["webapp.video-detail"].itemInfo &&
      j.__DEFAULT_SCOPE__["webapp.video-detail"].itemInfo.itemStruct;
  } catch { return null; }
  const v = item && item.video;
  if (!v || (want && String(item.id) !== want)) return null;
  const cands = (v.bitrateInfo || []).map((b) => {
    const pa = b && b.PlayAddr;
    const url = pa && pa.UrlList && (pa.UrlList.find((u) => String(u).includes("/aweme/v1/play/")) || pa.UrlList[pa.UrlList.length - 1]); // UrlList[0] 403s even same-IP; aweme proxy 206 (sandbox)
    const w = Number(pa && pa.Width || 0), h = Number(pa && pa.Height || 0);
    return {url, w, h, size: Number(pa && pa.DataSize || 0),
      short: Math.min(w, h), bitrate: Number(b.Bitrate || 0),
      h264: String(b.CodecType || "").includes("h264")};
  }).filter((c) => c.url && c.size > 0 && c.size <= 49 * 1024 * 1024);
  // 720 cap+floor: best rendition at <=720 short side; only if
  // none exists take the smallest above (never the 1080 original
  // when a 720 exists — 42.9MB/1080p60 black-box class 2026-12-19).
  const under = cands.filter((c) => c.short > 0 && c.short <= 720);
  const pool = under.length ? under : cands;
  pool.sort((a, b) => under.length
    ? (b.short - a.short) || ((b.h264) - (a.h264)) || (b.bitrate - a.bitrate)
    : (a.short - b.short) || ((b.h264) - (a.h264)) || (a.size - b.size));
  const dur = Number(v.duration || 0);
  if (pool.length)
    return {url: pool[0].url, size: pool[0].size, src: "ttDirect",
      width: pool[0].w, height: pool[0].h, duration: dur};
  const size = Number(v.size || 0);
  return (v.playAddr && size > 0 && size <= 49 * 1024 * 1024)
    ? {url: v.playAddr, size, src: "ttDirect",
       width: Number(v.width || 0), height: Number(v.height || 0),
       duration: dur} : null;
}


// TikTok black-box (نور screen 2026-12-19): sendVideo without
// width/height/duration -> Telegram guesses aspect and shows a
// black box. tikwm API carries no dims, so read tkhd from the
// MP4 head (moov is faststart-first on TikTok CDN) with one
// ranged fetch in parallel with the download decision.
function parseTkhd(b) {
  const dv = new DataView(b.buffer, b.byteOffset, b.byteLength);
  for (let i = 0; i + 8 < b.length; i++) {
    if (b[i] === 0x74 && b[i+1] === 0x6b && b[i+2] === 0x68 &&
        b[i+3] === 0x64) { // "tkhd"
      const boxSize = dv.getUint32(i - 4);
      const end = Math.min(b.length, i - 4 + boxSize);
      if (boxSize >= 84 && end - i >= 80) {
        const w = dv.getUint32(end - 8) / 65536;
        const h = dv.getUint32(end - 4) / 65536;
        if (w >= 16 && h >= 16 && w <= 7680 && h <= 7680)
          return {width: Math.round(w), height: Math.round(h)};
      }
    }
  }
  return null;
}
// v52 ttfast (نور 2026-12-21 TikTok ~10s): dims used to be a
// SECOND ranged fetch (256KB arrayBuffer, 4s timeout) started
// after resolve and AWAITED before upload could start — pure
// serial seconds when tikwm won (no dims in its payload). The
// download stream head already carries faststart moov/tkhd:
// peek up to 256KB / 900ms from dl itself, replay buffered
// chunks into the upload. No extra RTT, upload starts after
// bytes it needs anyway; miss -> proceed without dims.
async function peekDims(dl) {
  const reader = dl.body.getReader();
  const bufs = []; let total = 0, dims = null, done = false;
  let pending = null; // reuse a timed-out read: a second
  // concurrent reader.read() would swallow the first chunk
  const t0 = Date.now();
  while (total < 262144 && Date.now() - t0 < 900) {
    if (!pending) pending = reader.read();
    const r = await Promise.race([pending,
      new Promise((res) => setTimeout(() => res(null),
        Math.max(1, 900 - (Date.now() - t0))))]);
    if (!r) break; // slow head: stop peeking, replay what we have
    pending = null;
    if (r.done) { done = true; break; }
    bufs.push(r.value); total += r.value.byteLength;
    const head = new Uint8Array(total); let o = 0;
    for (const c of bufs) { head.set(c, o); o += c.byteLength; }
    dims = parseTkhd(head);
    if (dims) break;
  }
  let i = 0;
  const body = new ReadableStream({
    async pull(ctl) {
      if (i < bufs.length) { ctl.enqueue(bufs[i++]); return; }
      if (done) { ctl.close(); return; }
      const {done: d, value} = pending ? await pending
        : await reader.read();
      pending = null;
      if (d) ctl.close(); else ctl.enqueue(value);
    },
    async cancel(reason) { try { await reader.cancel(reason); } catch {} },
  });
  return {dims, dl: {ok: dl.ok, status: dl.status,
    headers: dl.headers, body}, peek_ms: Date.now() - t0,
    peek_bytes: total};
}
// 506-byte class: TikTok signed URLs are never URL-sent;
// the edge streams them multipart from the resolving egress
// (dlOk checks in the entrypoint replaced the old probe).

// ====================================================================
// 7. RACE / CACHE / GATE / FORWARD
// ====================================================================
function timed(name, site, promise) {
  const t0 = Date.now();
  return promise.then((v) => {
    logEvent("fastpath_racer", {site, racer: name, ok: !!v, dt_ms: Date.now() - t0});
    return v;
  }).catch((err) => {
    logEvent("fastpath_racer", {site, racer: name, ok: false,
      error: err && err.name ? err.name : "Error", dt_ms: Date.now() - t0});
    return null;
  });
}

// v77 IG: mirror proxies (og offload, uu/ee/zz/to /videos/) serve
// ~1MB/s; Telegram fetch gap 3.7s. Prefer direct Meta CDN.
function igDirectCdn(u) {
  try {
    const h = new URL(u).hostname;
    return h.endsWith("cdninstagram.com") || h.endsWith("fbcdn.net");
  } catch { return false; }
}
function igRace(promises, timeoutMs) {
  return new Promise((resolve) => {
    let left = promises.length, done = false, held = null, holdT = null;
    const finish = (v) => {
      if (done) return;
      done = true; clearTimeout(capT); if (holdT) clearTimeout(holdT);
      resolve(v);
    };
    const capT = setTimeout(() => finish(held), timeoutMs);
    for (const p of promises) p.then((v) => {
      if (done) return;
      if (v && typeof v === "string") {
        if (igDirectCdn(v)) return finish(v);
        if (!held) {
          held = v;
          // Proxy held briefly: a direct CDN candidate (embed/kk/og
          // hop) usually lands within ~900ms and Telegram fetches
          // Meta CDN far faster than mirror proxies (~1MB/s).
          holdT = setTimeout(() => finish(held), 200); // v80: embed CF-blocked often; 400 taxed every proxy reel
        }
      } else if (--left === 0) finish(held);
    }).catch(() => { if (!done && --left === 0) finish(held); });
  });
}

function firstSendable(promises, timeoutMs) {
  return new Promise((resolve) => {
    let left = promises.length, done = false;
    const t = setTimeout(() => { if (!done) { done = true; resolve(null); } }, timeoutMs);
    for (const p of promises) p.then((v) => {
      if (done) return;
      if (v && (typeof v === "string" || v.url)) { done = true; clearTimeout(t); resolve(v); }
      else if (--left === 0) { done = true; clearTimeout(t); resolve(null); }
    }).catch(() => { if (!done && --left === 0) { done = true; clearTimeout(t); resolve(null); } });
  });
}

async function edgeSecret(env) {
  const data = new TextEncoder().encode(env.BOT_TOKEN + ":edge-webhook-v1");
  const digest = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function falixSecret(env) {
  if (env.FALIX_SECRET) return env.FALIX_SECRET;
  const data = new TextEncoder().encode(env.BOT_TOKEN + ":primary-handoff-b124");
  const digest = await crypto.subtle.digest("SHA-256", data);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function logEvent(event, fields = {}) {
  // Cloudflare Observability / Live tail. Never log tokens, secrets,
  // message text, user/chat ids, or full media URLs.
  console.log(JSON.stringify({event, v: WORKER_VERSION, ...fields}));
}

function safeSnippet(text) {
  return String(text || "")
    .replace(/\b\d{6,}:[A-Za-z0-9_-]{20,}\b/g, "[redacted]")
    .replace(/\b[A-Fa-f0-9]{48,}\b/g, "[redacted]")
    .slice(0, 300);
}

// b178 shared file_id cache (competitor rule: cache-first, key =
// normalized platform+id, never raw URL). Edge Cache API for the
// instant local hit + Falix /edge/cache as the shared store, so a
// repeat is ~1s whichever side delivered first. Lookup runs in
// parallel with resolve; a miss costs nothing on the critical path.
function cacheKey(site, ig, fb, tt, xx, yt) {
  if (site === "instagram" && ig) return "ig:" + ig[1];
  if (site === "facebook" && fb) return "fb:" + fb[1];
  if (site === "tiktok" && tt && tt[1]) return "tt2:" + tt[1];
  if (site === "twitter" && xx) return "x:" + xx[1];
  if (site === "youtube" && yt) return "yt6:" + yt[1]; // v28 thumb: yt4 file_ids are black-screen
  return null;
}
/** Falix origin derived from the forward URL (one derivation, was 4 copies).
 * @param {{FALIX_FORWARD_URL?: string}} env @returns {string} */
function falixBase(env) {
  return (env.FALIX_FORWARD_URL ||
    "https://quadbot.falix.org/telegram/webhook")
    .replace(/\/telegram\/webhook$/, "");
}
async function cacheGet(env, key) {
  if (!key) return null;
  if (typeof caches !== "undefined") {
    try {
      const hit = await caches.default.match("https://fileid.cache/" + key);
      if (hit) { const fid = await hit.text(); if (fid) return fid; }
    } catch {}
  }
  try {
    const base = falixBase(env);
    const r = await fetch(base + "/edge/cache", {
      method: "POST",
      headers: {"content-type": "application/json",
        "x-telegram-bot-api-secret-token": await falixSecret(env)},
      body: JSON.stringify({op: "get", key}),
      signal: AbortSignal.timeout(1200),
    });
    const j = await r.json().catch(() => null);
    const fid = j && j.ok && j.hit ? j.file_id : null;
    if (fid) cachePutLocal(key, fid);
    return fid || null;
  } catch (err) {
    logEvent("fastpath_cache_get_error",
      {error: err && err.name ? err.name : "Error"});
    return null;
  }
}
function cachePutLocal(key, fid) {
  if (!key || !fid || typeof caches === "undefined") return;
  caches.default.put("https://fileid.cache/" + key,
    new Response(fid, {headers: {"cache-control": "max-age=604800"}}))
    .catch(() => null);
}
async function cachePut(env, key, fid, size) {
  if (!key || !fid) return;
  cachePutLocal(key, fid);
  try {
    const base = falixBase(env);
    await fetch(base + "/edge/cache", {
      method: "POST",
      headers: {"content-type": "application/json",
        "x-telegram-bot-api-secret-token": await falixSecret(env)},
      body: JSON.stringify({op: "put", key, file_id: fid, size: size || 0}),
      signal: AbortSignal.timeout(1500),
    });
  } catch (err) {
    logEvent("fastpath_cache_put_error",
      {error: err && err.name ? err.name : "Error"});
  }
}
function mintedFileId(res) {
  return (res && res.ok && res.result &&
    ((res.result.video && res.result.video.file_id) ||
     (res.result.audio && res.result.audio.file_id) ||
     (res.result.voice && res.result.voice.file_id) ||
     (res.result.document && res.result.document.file_id))) || null;
}

async function forwardOnce(env, update, reason = "passthrough", ackId = null) {
  // b175: Falix adopts the edge ack (same message, edited/deleted
  // there) instead of worker deleting it and Falix posting a second
  // "جارٍ تحميل …" — the visible ack swap نور reported.
  if (ackId) update = {...update, _edge_ack_id: ackId};
  const url = env.FALIX_FORWARD_URL || "https://quadbot.falix.org/telegram/webhook";
  const started = Date.now();
  let host = "invalid-url";
  try { host = new URL(url).hostname; } catch {}
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-telegram-bot-api-secret-token": await falixSecret(env),
      },
      body: JSON.stringify(update),
      signal: AbortSignal.timeout(10000),
    });
    const ok = res.status >= 200 && res.status < 300;
    const body = ok ? "" : safeSnippet(await res.text().catch(() => ""));
    logEvent("fastpath_forward", {
      reason,
      update_id: update && update.update_id,
      host,
      status: res.status,
      ok,
      dt_ms: Date.now() - started,
      ...(body ? {body} : {}),
    });
    return ok;
  } catch (err) {
    logEvent("fastpath_forward_error", {
      reason,
      update_id: update && update.update_id,
      host,
      error: err && err.name ? err.name : "Error",
      message: safeSnippet(err && err.message),
      dt_ms: Date.now() - started,
    });
    return false;
  }
}


// v84 forward-hold (no-downtime deploy): Falix restart/queue must
// not lose forwarded updates. Edge ack already shown; reel/TT/FB
// success paths never call forward, so frozen paths are untouched.
// Transient failure (throw/502/503/504) retries in-invocation,
// then SELF-continues (fresh waitUntil) up to ~180s total.
// Duplicate risk if Falix got it but response died: Falix dedupes
// by persisted update_id. Returns true when held by continuation
// so callers do NOT edit the ack into a failure prematurely.
async function forward(env, update, reason = "passthrough", ackId = null, attempt = 0) {
  const delays = [2000, 4000, 8000, 16000];
  for (let i = 0; i <= delays.length; i++) {
    if (await forwardOnce(env, update, reason, ackId)) return true;
    if (i < delays.length) await new Promise((r) => setTimeout(r, delays[i]));
  }
  if (attempt < 5 && env.SELF && env.WEBHOOK_SECRET) {
    const cr = await env.SELF.fetch("https://forward-continue/forward-continue", {
      method: "POST",
      headers: {"content-type": "application/json",
        "x-continue-secret": env.WEBHOOK_SECRET},
      body: JSON.stringify({update, reason, ackId, attempt: attempt + 1}),
    }).catch(() => null);
    logEvent("fastpath_forward_hold", {reason, attempt: attempt + 1,
      ok: !!(cr && cr.ok), update_id: update && update.update_id});
    if (cr && cr.ok) return true;
  }
  return false;
}

// Force-join gate, parallel with resolve. Fail-open on API error
// (matches Falix behaviour); definite non-member -> forward to Falix.
async function isMember(env, userId) {
  if (userId && typeof caches !== "undefined") {
    try {
      const hit = await caches.default.match(`https://member.cache/${userId}`);
      if (hit) return true;
    } catch {}
  }
  if (!userId) {
    logEvent("fastpath_member", {member: true, status: "no-user-id", fail_open: true});
    return true;
  }
  const res = await tg(env, "getChatMember",
    {chat_id: GATE_CHANNEL, user_id: userId}, 2500).catch((err) => {
      logEvent("fastpath_member_error", {
        error: err && err.name ? err.name : "Error",
        message: safeSnippet(err && err.message),
      });
      return null;
    });
  if (!res || !res.ok || !res.result) {
    logEvent("fastpath_member", {
      member: true,
      status: "api-error",
      fail_open: true,
      error_code: res && res.error_code,
      description: safeSnippet(res && res.description),
    });
    return true;
  }
  const member = ["creator", "administrator", "member"]
      .includes(res.result.status) ||
    (res.result.status === "restricted" &&
     res.result.is_member !== false);
  logEvent("fastpath_member", {member, status: res.result.status, fail_open: false});
  if (member && typeof caches !== "undefined") {
    // v79: non-blocking put (awaiting it delayed memberP/send),
    // TTL 600->3600 so getChatMember rarely gates delivery.
    caches.default.put(`https://member.cache/${userId}`,
      new Response("1", {headers: {"cache-control": "max-age=3600"}})).catch(() => null);
  }
  return member;
}


// b181/v27 (نور 2026-12-20): silent free allowance — a non-member's
// first 2 successful downloads pass with no subscription message;
// from the 3rd request the existing Falix gate message appears.
// Count lives on Falix (gate_free.json) via the authed /edge/cache
// channel. Members never touch this (zero added latency, IG frozen
// path unchanged); any error fails open like the gate itself.
async function gateFreeCall(env, op, userId) {
  try {
    const base = falixBase(env);
    const r = await fetch(base + "/edge/cache", {
      method: "POST",
      headers: {"content-type": "application/json",
        "x-telegram-bot-api-secret-token": await falixSecret(env)},
      body: JSON.stringify({op, user_id: userId}),
      signal: AbortSignal.timeout(1500),
    });
    const j = await r.json().catch(() => null);
    logEvent("fastpath_gate_free", {op, ok: !!(j && j.ok),
      free: !!(j && j.free), count: j && j.count});
    return j && j.ok ? j : null;
  } catch (err) {
    // Fail-open stays, but never silently: a dead gate channel
    // otherwise looks exactly like "everyone is allowed".
    logEvent("fastpath_gate_free_error", {op,
      error: err && err.name ? err.name : "Error"});
    return null;
  }
}
async function gateAllowed(env, userId) {
  if (await isMember(env, userId)) return true;
  const j = await gateFreeCall(env, "gate_check", userId);
  return j ? !!j.free : true; // fail open
}

// Streaming multipart: download and Telegram upload overlap instead
// of blob() (full download, then full upload = 2x transfer time for
// >19.5MB). Manual body: preamble + media stream + epilogue.
// ====================================================================
// 8. MULTIPART STREAM + TUNNEL + ACK
// ====================================================================
async function sendMultipartStream(env, chatId, replyId, dl, size, exactLen = 0, kind = "video", meta = null, timeoutMs = 60000, minimal = false, stallMs = 12000, coalesceBytes = 0) {
  // v28 black-screen: attach a real thumbnail part (YT only —
  // meta.thumbnail is set nowhere else, IG/TT/FB bytes unchanged).
  // mqdefault = 320x180 JPEG, inside Telegram's thumb contract.
  // Fetch overlaps the already-started download stream; failure
  // just sends without a thumbnail, never blocks delivery.
  let thumbBytes = null;
  if (kind === "video" && meta && meta.thumbnail && !minimal) {
    try {
      const tr = await fetch(meta.thumbnail,
        {signal: AbortSignal.timeout(300)});
      if (tr.ok) {
        const tb = new Uint8Array(await tr.arrayBuffer());
        if (tb.byteLength > 1024 && tb.byteLength < 200 * 1024)
          thumbBytes = tb;
      }
    } catch {}
  }
  const boundary = "----dmanager" + Math.random().toString(36).slice(2);
  const enc = new TextEncoder();
  const field = (n, v) =>
    `--${boundary}\r\nContent-Disposition: form-data; name="${n}"\r\n\r\n${v}\r\n`;
  const pre = enc.encode(
    field("chat_id", chatId) +
    (minimal ? "" : field("caption", "@Dmanager_app")) +
    field("reply_to_message_id", replyId) +
    (kind === "video" ? field("supports_streaming", "true") : "") +
    (!minimal && meta && meta.duration ? field("duration", Math.round(meta.duration)) : "") +
    (kind === "video" && meta && meta.width ? field("width", meta.width) : "") +
    (kind === "video" && meta && meta.height ? field("height", meta.height) : "") +
    (kind === "audio" && meta && meta.title ? field("title", meta.title) : "") +
    (kind === "audio" && meta && meta.performer ? field("performer", meta.performer) : "") +
    (thumbBytes ? field("thumbnail", "attach://thumb") : "") +
    `--${boundary}\r\nContent-Disposition: form-data; name="${kind}"; ` +
    `filename="${String((meta && meta.filename) || (kind === "audio" ? "audio.m4a" : kind === "voice" ? "voice.ogg" : "video.mp4")).replace(/["\\\r\n]/g, " ")}"\r\n` +
    `Content-Type: ${kind === "audio" ? "audio/mp4" : kind === "voice" ? "audio/ogg" : "video/mp4"}\r\n\r\n`);
  const thumbHead = thumbBytes ? enc.encode(
    `\r\n--${boundary}\r\nContent-Disposition: form-data; ` +
    `name="thumb"; filename="thumb.jpg"\r\n` +
    `Content-Type: image/jpeg\r\n\r\n`) : null;
  const post = enc.encode(`\r\n--${boundary}--\r\n`);
  let seen = 0;
  const counter = new TransformStream({
    transform(chunk, ctl) {
      seen += chunk.byteLength;
      if (seen > 49 * 1024 * 1024) throw new Error("too-large");
      ctl.enqueue(chunk);
    },
  });
  // v49 ytstream (2026-12-20 first byte 2.72s -> BrokenPipe
  // ~7.5s): eager start() pulled the tunnel unbounded into the
  // upload queue (no backpressure) and the stall watchdog
  // errored the body mid-upload on a natural mux chunk gap
  // (ordered bulk spans can gap tens of seconds while helper
  // still succeeds inside its 75s deadline) -> edge cancelled
  // tunnel -> helper BrokenPipe. Pull-based now: one tunnel
  // chunk per downstream pull, stall timer cleared per read,
  // downstream cancel propagates to the tunnel reader.
  // stallMs=0 (YouTube callers) disables the watchdog; the
  // 90s upload timeout + helper deadline bound a dead tunnel.
  // TikTok/FB keep their 12s watchdog unchanged.
  let chunks = 0, maxGapMs = 0, lastChunkAt = Date.now();
  const upT0 = Date.now();
  const reader = dl.body.pipeThrough(counter).getReader();
  let stage = 0;
  const body = new ReadableStream({
    async pull(ctl) {
      try {
        if (stage === 0) { stage = 1; ctl.enqueue(pre); return; }
        // v52 ttfast: TT CDN chunks can be tiny; one enqueue per
        // downstream pull = thousands of small writes to Telegram.
        // coalesceBytes>0 (TikTok only) batches reads to ~256KB
        // per pull; default 0 = byte-identical for IG/FB/YT.
        let done = false, value = null;
        const parts = []; let partsLen = 0;
        while (!done && partsLen < Math.max(1, coalesceBytes)) {
          const readP = reader.read();
          let timer = null;
          const r = stallMs > 0
            ? await Promise.race([readP, new Promise((_, rej) => {
                timer = setTimeout(() => rej(new Error("tunnel-stall")),
                  chunks === 0 ? Math.max(stallMs, 30000) : stallMs);
              })]).finally(() => clearTimeout(timer))
            : await readP;
          done = r.done;
          if (!done) { parts.push(r.value); partsLen += r.value.byteLength; }
        }
        if (partsLen) {
          if (parts.length === 1) value = parts[0];
          else { value = new Uint8Array(partsLen); let o = 0;
            for (const c of parts) { value.set(c, o); o += c.byteLength; } }
          done = false; // buffered bytes first; EOF next pull
        }
        if (done) {
          stage = 2;
          if (thumbBytes) { ctl.enqueue(thumbHead); ctl.enqueue(thumbBytes); }
          ctl.enqueue(post);
          ctl.close();
          return;
        }
        const now = Date.now();
        if (chunks > 0) maxGapMs = Math.max(maxGapMs, now - lastChunkAt);
        lastChunkAt = now; chunks++;
        ctl.enqueue(value);
      } catch (err) {
        try { await reader.cancel(err); } catch {}
        ctl.error(err);
      }
    },
    async cancel(reason) {
      try { await reader.cancel(reason); } catch {}
    },
  });
  const headers = {"content-type": `multipart/form-data; boundary=${boundary}`};
  // TikTok fix (2026-12-19): chunked multipart (no Content-Length)
  // is rejected/slow at Telegram's edge; when the download response
  // itself declares an exact length, declare the full body length.
  // Opt-in per caller so the frozen IG/FB path is byte-unchanged.
  if (exactLen > 0)
    headers["content-length"] = String(pre.byteLength + exactLen +
      post.byteLength + (thumbBytes
        ? thumbHead.byteLength + thumbBytes.byteLength : 0));
  let up;
  try {
    up = await fetch(
      `https://api.telegram.org/bot${env.BOT_TOKEN}/${TG_METHOD[kind] || "sendVideo"}`,
      {method: "POST", headers, body, duplex: "half",
       signal: AbortSignal.timeout(timeoutMs)});
  } catch (err) {
    err.seen = seen; err.chunks = chunks; err.maxGapMs = maxGapMs;
    err.ms = Date.now() - upT0;
    throw err;
  }
  const res = await up.json().catch(() => null);
  return {res, seen, chunks, maxGapMs, ms: Date.now() - upT0};
}

// Tunnel fetch: timeout covers HEADERS only. AbortSignal.timeout on
// the whole fetch aborted large YT bodies mid-stream at 20s, then
// the request forwarded to slow Falix and the ack sat stuck for
// minutes re-downloading (10d8zSYP1As, 2026-12-19). Body stall is
// bounded by the Telegram upload timeout instead.
async function fetchTunnel(url, env) {
  // v50 ytunnel (2026-12-21 resolve-ok/no-tunnel-enter): tunnel
  // URL origin comes from helper PUBLIC_BASE/Host; if that origin
  // is stale/unreachable the fetch dies before helper ever logs
  // tunnel enter. Pin origin to COBALT_URL (the host that just
  // answered resolve), keep path+token, log host+attempt, and
  // retry network errors once instead of clear-failing blind.
  try {
    if (env && env.COBALT_URL && String(url).includes("/tunnel/")) {
      const u = new URL(url), c = new URL(env.COBALT_URL);
      if (u.origin !== c.origin) {
        logEvent("fastpath_yt_tunnel_origin", {from: u.host, to: c.host});
        u.protocol = c.protocol; u.host = c.host; url = u.toString();
      }
    }
  } catch {}
  for (let attempt = 0; attempt < 3; attempt++) {
    logEvent("fastpath_yt_tunnel_fetch", {attempt,
      host: (() => { try { return new URL(url).host; } catch { return ""; } })()});
    const ctl = new AbortController();
    // Headers timeout must cover helper MATERIALIZE (download+mux
    // happen before first response byte): 10s aborted large YT
    // tunnels pre-headers and forwarded to slow Falix even though
    // the helper then finished and cached the file. Body stall
    // stays bounded by the upload watchdog/timeout downstream.
    const t = setTimeout(() => ctl.abort(), 50000); // v30 budget: was 90s, stacked to minutes
    try {
      const r = await fetch(url, {
        headers: {referer: "https://www.youtube.com/",
          "accept-encoding": "identity"},
        signal: ctl.signal});
      // 429 busy / 502-503 helper fail / 520-524 Cloudflare-origin
      // transient (520 in 55ms, tunnel never entered helper):
      // token stays valid; retry beats clear-fail/Falix. 52x gets
      // two retries (2s,4s) as origin may need a moment to return.
      const retryable = r.status === 429 || r.status === 502 ||
        r.status === 503 || (r.status >= 520 && r.status <= 524);
      const maxRetry = (r.status >= 520 && r.status <= 524) ? 2 : 1;
      if (retryable && attempt < maxRetry) {
        logEvent("fastpath_tunnel_retry", {status: r.status, attempt});
        if (r.body) r.body.cancel().catch(() => null);
        await new Promise((res) => setTimeout(res, 2000 * (attempt + 1)));
        continue;
      }
      return r;
    } catch (e) {
      logEvent("fastpath_yt_tunnel_error", {attempt,
        error: e && e.name ? e.name : "Error",
        message: safeSnippet(e && e.message)});
      if (attempt === 1) throw e;
      await new Promise((res) => setTimeout(res, 1000));
    } finally { clearTimeout(t); }
  }
}

// Extract-audio button AFTER video delivery (نور 2026-12-19):
// video arrives first with no choice delay; tap -> audio delivered
// as a separate message. Attached via editMessageReplyMarkup so
// no send path (incl. frozen IG) changes. Callback ytx:<vid>:<orig>.
async function addAudioButton(env, chatId, messageId, vid, origId) {
  if (!messageId || !vid) return;
  const res = await tg(env, "editMessageReplyMarkup", {
    chat_id: chatId, message_id: messageId,
    reply_markup: {inline_keyboard: [[
      {text: "🎵 استخراج الصوت",
       callback_data: `ytx:${vid}:${origId || messageId}`}]]}},
    10000).catch(() => null);
  logEvent("fastpath_yt_audio_btn", {ok: !!(res && res.ok),
    error_code: res && res.error_code});
}

// Song choice delivery (callback tap): separate ack message like the
// normal loading ack, stream tunnel from helper, delete ack on
// success. Audio cache key yta:<id> never collides with video yt:<id>.
// v28: ack delete was one-shot; a transient API failure left
// "جارٍ تحميل youtube…" above the delivered Short (نور screen
// 2026-12-20). Retry bounded; not-found counts as done.
async function deleteAck(env, chatId, ackId) {
  for (let i = 0; i < 3; i++) {
    const del = await tg(env, "deleteMessage",
      {chat_id: chatId, message_id: ackId}, 10000).catch(() => null);
    if (del && del.ok) return true;
    if (del && /not found/i.test(del.description || "")) return true;
    logEvent("fastpath_ack_delete_retry", {attempt: i,
      error_code: del && del.error_code,
      description: safeSnippet(del && del.description)});
    await new Promise((r) => setTimeout(r, 700 * (i + 1)));
  }
  return false;
}

async function falixYtPair(env, chatId, replyId, ackId, vid, mode) {
  // Non-WARP fallback: Falix resolves Invidious itself (b183
  // /edge/yt-pair). 202 means Falix owns ack+delivery; any other
  // result leaves the existing clear-fail path untouched.
  try {
    const base = falixBase(env);
    const r = await fetch(base + "/edge/yt-pair", {method: "POST", headers: {"content-type": "application/json", "x-telegram-bot-api-secret-token": await falixSecret(env)}, body: JSON.stringify({vid, chat_id: chatId, reply_to: replyId, ack_id: ackId, mode}), signal: AbortSignal.timeout(4000)});
    logEvent("fastpath_yt_falix_pair", {mode, status: r.status, ok: r.status === 202});
    return r.status === 202;
  } catch (e) { logEvent("fastpath_yt_falix_pair", {mode, status: 0, ok: false, error: e && e.name || "Error"}); return false; }
}
// ====================================================================
// 9. YOUTUBE DELIVERY (choice tap / continuation)
// ====================================================================
async function deliverYt(env, chatId, replyId, vid, mode, from, attempt = 0, ackIdIn = null) {
  const kind = ["audio", "voice"].includes(mode) ? mode : "video";
  const cKey = (kind === "audio" ? "yta6:" : kind === "voice" ? "ytv9:" : "yt6:") + vid;
  const tgMethod = TG_METHOD[kind];
  const ackP = ackIdIn ? Promise.resolve({result: {message_id: ackIdIn}})
    : tg(env, "sendMessage", {chat_id: chatId,
      text: "⏳ جارٍ تحميل youtube…", reply_to_message_id: replyId}, 10000)
      .catch(() => null); // parallel with cache/resolve below
  let ackId = ackIdIn || null, continued = false, pairTried = false;
  let sent = false, minted = null, sentMsgId = null, candErr = "";
  const t0 = Date.now();
  // v87: Falix pair exactly once per deliverYt job, whatever the
  // trigger (oversize inv pair / login / too_big / no-cand).
  const tryFalixPair = async () => {
    if (pairTried) return false;
    pairTried = true;
    ackId = (await ackP)?.result?.message_id || ackId;
    if (await falixYtPair(env, chatId, replyId, ackId, vid, kind)) {
      continued = true; return true;
    }
    return false;
  };
  try {
    // v87 <=10s: invEdge resolve starts in parallel with the
    // cache lookup instead of after its up-to-400ms race; a cache
    // hit simply ignores the in-flight resolve.
    const invP = ytInvidiousEdge(vid, kind).catch(() => null);
    const cached = await Promise.race([cacheGet(env, cKey),
      new Promise((r) => setTimeout(() => r(null), 400))]);
    if (cached) {
      const res = await tg(env, tgMethod,
        {chat_id: chatId, [kind]: cached, caption: "@Dmanager_app",
         reply_to_message_id: replyId,
         ...(kind === "video" ? {supports_streaming: true} : {})});
      sent = !!(res && res.ok);
      if (sent) sentMsgId = res.result && res.result.message_id;
      logEvent("fastpath_yt_branch", {mode: kind, branch: "cached",
        ok: sent, error_code: res && res.error_code});
      if (!sent && typeof caches !== "undefined")
        caches.default.delete("https://fileid.cache/" + cKey).catch(() => null);
    }
    if (!sent) {
      let cand = await invP;
      if (ytOversizePair(cand)) {
        // v87: >49MB inv pair can never upload from the edge
        // (50MB bot cap) — straight to Falix pair (Local Bot API
        // there), skipping the helper mux entirely.
        candErr = "error.api.youtube.too_big"; cand = null;
        await tryFalixPair();
      } else if (cand && cand.pair)
        cand = await ytStream(env, vid, kind, cand.pair);
      else if (!cand || cand.errorCode)
        cand = await ytStream(env, vid, kind);
      if (cand && cand.slow && attempt < 12 && env.SELF) {
        // Fresh invocation = fresh waitUntil budget; helper keeps
        // materializing detached, ack stays, no duplicate send
        // (nothing was uploaded yet in this invocation).
        ackId = (await ackP)?.result?.message_id || ackId;
        // Poll spacing (v87 tightened 6000 flat -> 2s/3s/5s):
        // near-ready files land inside the <=10s bar, later polls
        // still leave materialize room without burning attempts.
        await new Promise((r) => setTimeout(r, ytPollDelayMs(attempt)));
        const cr = await env.SELF.fetch("https://yt-continue/yt-continue", {
          method: "POST",
          headers: {"content-type": "application/json",
            "x-continue-secret": env.WEBHOOK_SECRET || ""},
          body: JSON.stringify({chatId, replyId, vid, mode: kind,
            ackId, attempt: attempt + 1})}).catch(() => null);
        logEvent("fastpath_yt_continue", {mode: kind, attempt,
          ok: !!(cr && cr.ok)});
        if (cr && cr.ok) { continued = true; cand = null; }
        else candErr = cand.errorCode;
      } else if (cand && cand.errorCode) {
        candErr = cand.errorCode; cand = null;
      }
      // Routing guard: helper echoes the mode it actually routed.
      // Mismatch (e.g. voice tap -> m4a) = re-resolve once instead
      // of feeding sendVoice a file Telegram must reject.
      if (cand && cand.mode && cand.mode !== kind) {
        // v43: re-resolving re-extracts (helper log extract x2)
        // and returns the same routing. Log only; stream branch
        // below still requests the tunnel exactly once.
        logEvent("fastpath_yt_route_mismatch", {want: kind,
          got: cand.mode});
      }
      // v47 branch trace (2026-12-20 resolve-ok/no-tunnel again):
      // every deliverYt exit was indistinguishable in logs. One
      // line names the branch BEFORE acting: cached / error /
      // ready-url (<=19.5MB direct only) / tunnel-stream (any
      // size incl. >19.5MB — size never gates the tunnel) /
      // no-cand. If resolve logged and this line says
      // tunnel-stream but helper shows no tunnel enter, the
      // fetch itself died in transit; fastpath_yt_tunnel below
      // then carries its status/error.
      // v87: login/too_big are no longer excluded — they are
      // exactly the burned-egress class Falix pair exists for.
      // Once only (tryFalixPair guard); pair failure falls to
      // the existing too_big/login clear-fail wording below.
      if (ytPairFallback(continued, cand)) await tryFalixPair();
      if (!continued) logEvent("fastpath_yt_branch", {mode: kind,
        branch: !cand ? "no-cand"
          : ((kind === "video" || kind === "audio") && cand.ready && cand.url &&
             cand.size > 0 && cand.size <= 19.5 * 1024 * 1024)
            ? "ready-url" : "tunnel-stream",
        size: cand ? cand.size : 0, ready: !!(cand && cand.ready),
        tunnel: !!(cand && cand.url &&
          String(cand.url).includes("/tunnel/")),
        error_code: candErr || ""});
      // v43 root: cand.ready was ignored, so a TUNNEL url <=19.5MB
      // was sent to Telegram as a ready-link. Telegram HEAD/GETs
      // the tunnel itself (or the live HEAD-poll gate waited on
      // it), edge never requested the tunnel, tg timed out at
      // 12s, then Falix fallback re-extracted. Ready-link ONLY
      // for a true direct link (helper ready:true); tunnel cands
      // go straight to fetchTunnel stream below, no HEAD polling.
      // v58 ytack: helper already returns ready:true direct audio
      // <=19.5MB, but this branch was video-only, so audio took an
      // extra CF fetchTunnel+multipart hop (and its ambiguous-
      // response ack orphan). Telegram fetches audio URL itself;
      // failure falls through to multipart on cand.url below.
      // Voice stays excluded (needs ogg conversion helper-side).
      if ((kind === "video" || kind === "audio") && cand && cand.ready && cand.url &&
          cand.size > 0 && cand.size <= 19.5 * 1024 * 1024) {
        // Wide fix v17: Telegram fetches the materialized tunnel
        // file itself (length+range+faststart from helper v9) —
        // removes the Cloudflare streaming hop entirely. Failure
        // falls through to multipart on the same cached file.
        const res = await tg(env, tgMethod,
          {chat_id: chatId, [kind]: cand.url, caption: "@Dmanager_app",
           reply_to_message_id: replyId,
           ...(kind === "video" ? {supports_streaming: true,
             ...(cand.duration ? {duration: Math.round(cand.duration)} : {}),
             ...(cand.width ? {width: cand.width} : {}),
             ...(cand.height ? {height: cand.height} : {}),
             ...(cand.thumbnail ? {thumbnail: cand.thumbnail} : {})} : {})},
          12000).catch(() => null);
        sent = !!(res && res.ok);
        if (sent) { minted = mintedFileId(res);
          sentMsgId = res.result && res.result.message_id; }
        logEvent("fastpath_send_video", {site: "youtube", mode: kind,
          size: cand.size, ok: sent, src: "yt-direct-url",
          error_code: res && res.error_code});
      }
      // v87 audio filename = title on the multipart path. The
      // ready-url send above keeps the helper filename (Telegram
      // fetches that URL itself); only our own upload renames.
      if (!sent && kind === "audio" && cand && cand.title)
        cand = {...cand, filename: ytAudioFilename(cand.title)};
      if (!sent && cand && (cand.url || cand._dl)) {
        let dlErr = "";
        const dl = cand._dl || await fetchTunnel(cand.url, env).catch((e) => {
          dlErr = e && e.name ? e.name : "Error"; return null; });
        const dlLen = dl ? Number(dl.headers.get("content-length") || 0) : 0;
        const dlType = dl ? (dl.headers.get("content-type") || "") : "";
        logEvent("fastpath_yt_tunnel", {mode: kind,
          status: dl ? dl.status : 0, ok: !!(dl && dl.ok && dl.body),
          size: dlLen, type: dlType.slice(0, 40), error: dlErr});
        if (kind === "voice" && dl && dl.ok && !dlType.includes("ogg"))
          logEvent("fastpath_yt_voice_wrong_type", {content_type: dlType});
        // exactLen: materialized file declares content-length
        // (pass it through); stream-mux is chunked, dlLen=0, and
        // exactLen MUST stay 0 — declaring cand.size (v+a est)
        // would hang/truncate Telegram. >49MB declared = too_big
        // class: cancel + clear fail below, never Falix re-extract.
        if (dl && dlLen > 49 * 1024 * 1024) {
          candErr = "error.api.youtube.too_big";
          if (dl.body) dl.body.cancel().catch(() => null);
        }
        if (dl && dl.ok && dl.body && dlLen <= 49 * 1024 * 1024 &&
            (kind !== "voice" || dlType.includes("ogg"))) {
          let res = null, seen = 0, upMs = 0, upChunks = 0, maxGapMs = 0;
          try {
            ({res, seen, ms: upMs, chunks: upChunks, maxGapMs} =
              await sendMultipartStream(
                env, chatId, replyId, dl, 0, dlLen, kind, cand,
                180000, false, 0)); // YT: no stall-kill, 180s bound
          } catch (e) {
            // v58 ytack orphan root: full body pulled by Telegram
            // (pull-based stream, seen==dlLen) but response lost/
            // timed out -> file delivered, sent stayed false, ack
            // edited to error above it. Ambiguous-complete counts
            // as sent for ack/cache; never error-edit a delivery.
            seen = (e && e.seen) || 0; upMs = (e && e.ms) || 0;
            if (dlLen > 0 && seen >= dlLen) {
              sent = true;
              logEvent("fastpath_yt_ambiguous_sent", {mode: kind,
                seen, dl_len: dlLen, error: e && e.name});
            } else throw e;
          }
          // res.ok is authoritative (Telegram accepted = delivered);
          // seen>=10240 wrongly failed tiny-but-delivered files.
          // res null + full body pulled = same ambiguous class.
          if (!sent) sent = !!(res && res.ok) ||
            (!res && dlLen > 0 && seen >= dlLen);
          if (sent) { minted = mintedFileId(res);
            sentMsgId = res && res.result && res.result.message_id; }
          logEvent("fastpath_send_video", {site: "youtube", mode: kind,
            method: tgMethod, size: seen, ok: sent, up_ms: upMs,
            up_chunks: upChunks, max_gap_ms: maxGapMs,
            error_code: res && res.error_code,
            description: safeSnippet(res && res.description)});
          if (!sent && kind === "voice") {
            // Voice fail 2026-12-19 was blind (no description
            // logged). Retry once with minimal fields only
            // (no caption/duration) on the helper-cached file.
            const cand2 = await ytStream(env, vid, kind).catch(() => null);
            const dl2 = cand2 && cand2._dl ? cand2._dl : null;
            const dlLen2 = dl2 ? Number(dl2.headers.get("content-length") || 0) : 0;
            if (dl2 && dl2.ok && dl2.body && dlLen2 <= 49 * 1024 * 1024) {
              const r2 = await sendMultipartStream(
                env, chatId, replyId, dl2, 0, dlLen2, kind, cand,
                180000, true, 0);
              sent = !!(r2.res && r2.res.ok);
              if (sent) { minted = mintedFileId(r2.res);
                sentMsgId = r2.res && r2.res.result &&
                  r2.res.result.message_id; }
              logEvent("fastpath_send_video", {site: "youtube",
                mode: kind, method: tgMethod, size: r2.seen, ok: sent,
                retry: "minimal",
                error_code: r2.res && r2.res.error_code,
                description: safeSnippet(r2.res && r2.res.description)});
            }
          }
        }
      }
    }
  } catch (err) {
    logEvent("fastpath_error", {site: "youtube", mode: kind,
      error: err && err.name ? err.name : "Error",
      message: safeSnippet(err && err.message),
      seen: err && err.seen, up_ms: err && err.ms,
      max_gap_ms: err && err.maxGapMs});
  }
  ackId = (await ackP)?.result?.message_id || ackId;
  if (continued) {
    logEvent("fastpath_yt_done", {mode: kind, sent: false,
      continued: true, attempt, ms: Date.now() - t0});
    return false;
  }
  if (ackId && sent) {
    await deleteAck(env, chatId, ackId);
    await Promise.all([
      sent && minted ? cachePut(env, cKey, minted, 0) : null,
      kind === "video" ? addAudioButton(env, chatId, sentMsgId, vid, replyId) : null]);
  }
  else if (ackId && typeof candErr === "string" &&
      /too_big|login/.test(candErr))
    await tg(env, "editMessageText", {chat_id: chatId, message_id: ackId,
      text: candErr.includes("too_big")
        ? "الفيديو كبير جدًا للتحميل هنا."
        : "يوتيوب طالب تحقق دلوقتي، جرّب بعد شوية."}).catch(() => null);
  else if (ackId) {
    // v43: NO Falix forward from the choice path. Forwarding
    // re-resolves + re-extracts on Falix (helper log extract x2,
    // minutes, orphan ack). Resolve already ran once here; a
    // failure is a clear refusal, ack edited, nothing re-done.
    logEvent("fastpath_yt_clear_fail", {mode: kind,
      ms: Date.now() - t0, error_code: candErr || ""});
    await tg(env, "editMessageText", {chat_id: chatId, message_id: ackId,
      text: "حصلت مشكلة، جرّب تاني."}).catch(() => null);
  }
  logEvent("fastpath_yt_done", {mode: kind, sent,
    ms: Date.now() - t0, error_code: candErr || ""});
  return sent;
}

// ====================================================================
// 10. ENTRYPOINT — routing, callbacks, ack, send, forward
// ====================================================================
export default {
  async fetch(req, env, ctx) {
    const url0 = new URL(req.url);
    // One-time setup/rollback, guarded by WEBHOOK_SECRET so the bot
    // token never leaves Cloudflare: GET /setup?k=SECRET points the
    // Telegram webhook here; GET /rollback?k=SECRET deletes it
    // (then set EDGE_WEBHOOK=0 on Falix + restart to resume polling).
    if (req.method === "GET" && (url0.pathname === "/setup" || url0.pathname === "/rollback")) {
      if (!env.WEBHOOK_SECRET || url0.searchParams.get("k") !== env.WEBHOOK_SECRET)
        return new Response("no", {status: 403});
      const res = url0.pathname === "/setup"
        ? await tg(env, "setWebhook", {url: url0.origin + "/",
            secret_token: await edgeSecret(env),
            allowed_updates: ["message", "edited_message", "channel_post",
              "callback_query", "inline_query", "chosen_inline_result",
              "chat_member", "my_chat_member"]})
        : await tg(env, "deleteWebhook", {drop_pending_updates: false});
      return Response.json(res);
    }
    if (req.method === "GET" && url0.pathname.startsWith("/invtest/")) {
      if (!env.WEBHOOK_SECRET || url0.searchParams.get("k") !== env.WEBHOOK_SECRET)
        return new Response("no", {status: 403});
      const vid = url0.pathname.slice(9);
      if (!/^[A-Za-z0-9_-]{11}$/.test(vid))
        return new Response("bad", {status: 400});
      return Response.json({v: WORKER_VERSION,
        bases: await invDiag(vid)});
    }
    if (req.method !== "POST")
      return new Response("ok " + WORKER_VERSION,
        {headers: {"x-worker-version": WORKER_VERSION,
          "x-yt-resolve-timeout-ms": String(YT_RESOLVE_TIMEOUT_MS)}});
    if (url0.pathname === "/forward-continue") {
      if (!env.WEBHOOK_SECRET ||
          req.headers.get("x-continue-secret") !== env.WEBHOOK_SECRET)
        return new Response("no", {status: 403});
      const b = await req.json().catch(() => null);
      if (!b || !b.update || typeof b.update !== "object")
        return new Response("bad", {status: 400});
      ctx.waitUntil((async () => {
        const ok = await forward(env, b.update, b.reason || "held",
          b.ackId || null, Number(b.attempt) || 1);
        if (!ok && b.ackId && b.update.message && b.update.message.chat) {
          await tg(env, "editMessageText", {chat_id: b.update.message.chat.id,
            message_id: b.ackId, text: "حصلت مشكلة، جرّب تاني."}).catch(() => null);
        }
      })());
      return new Response("ok");
    }
    if (url0.pathname === "/yt-continue") {
      if (!env.WEBHOOK_SECRET ||
          req.headers.get("x-continue-secret") !== env.WEBHOOK_SECRET)
        return new Response("no", {status: 403});
      const b = await req.json().catch(() => null);
      if (!b || !/^[A-Za-z0-9_-]{11}$/.test(b.vid || ""))
        return new Response("bad", {status: 400});
      ctx.waitUntil(deliverYt(env, b.chatId, b.replyId, b.vid,
        b.mode, null, Number(b.attempt) || 0, b.ackId || null));
      return new Response("ok");
    }
    const givenSecret = req.headers.get("x-telegram-bot-api-secret-token");
    if (givenSecret !== await edgeSecret(env) &&
        !(env.WEBHOOK_SECRET && givenSecret === env.WEBHOOK_SECRET))
      return new Response("no", {status: 403});
    const update = await req.json().catch(() => null);
    // Song choice tap: ytc:<a|v>:<vid>:<orig_msg_id>. Delete the
    // choice message first (separate message, nothing was loading),
    // then deliver with its own ack. Other callbacks -> Falix.
    const cb = update && update.callback_query;
    if (cb && typeof cb.data === "string" &&
        (cb.data.startsWith("ytc:") || cb.data.startsWith("ytx:"))) {
      const isExtract = cb.data.startsWith("ytx:");
      const parts = cb.data.split(":");
      const m = isExtract ? "a" : parts[1];
      const vid = isExtract ? parts[1] : parts[2];
      const origId = isExtract ? parts[2] : parts[3];
      const chat = cb.message && cb.message.chat;
      if (chat && chat.type === "private" && /^[A-Za-z0-9_-]{11}$/.test(vid || "")) {
        ctx.waitUntil((async () => {
          // Parallel with deliverYt ack: serial answer+delete was
          // 2 RTT before loading ack even started (4-6s screen).
          tg(env, "answerCallbackQuery",
            {callback_query_id: cb.id}, 5000).catch(() => null);
          if (!isExtract && cb.message && cb.message.message_id)
            tg(env, "deleteMessage", {chat_id: chat.id,
              message_id: cb.message.message_id}, 5000).catch(() => null);
          const tapMode = m === "a" ? "audio" : m === "o" ? "voice" : "video";
          logEvent("fastpath_yt_song_tap", {mode: tapMode,
            extract: isExtract});
          const ytSent = await deliverYt(env, chat.id,
            Number(origId) || undefined, vid, tapMode, cb.from);
          if (ytSent && !isExtract && cb.from && cb.from.id)
            await gateFreeCall(env, "gate_note", cb.from.id);
        })());
        return new Response("ok");
      }
    }
    const msg = update && update.message;
    const text = (msg && (msg.text || msg.caption)) || "";
    // Private chats + IG/FB links only; everything else -> Falix unchanged.
    if (!msg || !msg.chat || msg.chat.type !== "private" || (!IG_RE.test(text) && !FB_RE.test(text) && !TT_RE.test(text) && !X_RE.test(text) && !(YT_RE.test(text) && env.COBALT_URL))) {
      // v86: passthrough links (Pixeldrain/file hosts/anime) had NO
      // edge ack; a Falix restart/dedupe/ack failure looked like the
      // bot ignored the message. Ack first at edge, Falix adopts it.
      const linkM = msg && msg.chat && msg.chat.type === "private"
        ? text.match(/https?:\/\/[^\s]+/i) : null;
      if (linkM) {
        const host = (() => { try { return new URL(linkM[0]).hostname.replace(/^www\./, ""); } catch { return "الرابط"; } })();
        ctx.waitUntil((async () => {
          const ack = await tg(env, "sendMessage", {
            chat_id: msg.chat.id, text: `⏳ جارٍ تحميل ${host}…`,
            reply_to_message_id: msg.message_id}, 10000).catch(() => null);
          const ackId = ack && ack.result && ack.result.message_id;
          logEvent("fastpath_passthrough_ack", {host, ok: !!ackId,
            update_id: update.update_id});
          const ok = await forward(env, update, "passthrough", ackId || null);
          if (!ok && ackId) await tg(env, "editMessageText", {
            chat_id: msg.chat.id, message_id: ackId,
            text: "حصلت مشكلة، جرّب تاني."}).catch(() => null);
        })());
      } else ctx.waitUntil(forward(env, update, "passthrough"));
      return new Response("ok");
    }
    ctx.waitUntil((async () => {
      const ig = text.match(IG_RE), fbM = text.match(FB_RE), tt = text.match(TT_RE), xx = text.match(X_RE), yt = text.match(YT_RE);
      const fb = fbM ? [fbM[0], fbM.slice(1).find(Boolean)] : null;
      const site = ig ? "instagram" : (fb ? "facebook" : (tt ? "tiktok" : (xx ? "twitter" : "youtube")));
      if (fb) logEvent("fastpath_fb_match", {
        kind: /^\d+$/.test(fb[1] || "") ? "numeric" : "share"});
      let ackId = null, ackP = null, sent = false, forwarded = false, minted = null, sentMsgId = null;
      try {
        const makeAck = () => tg(env, "sendMessage",
          {chat_id: msg.chat.id, text: `⏳ جارٍ تحميل ${site}…`, reply_to_message_id: msg.message_id}, 10000)
          .then((ack) => {
            logEvent("fastpath_ack", {site, update_id: update.update_id,
              ok: !!(ack && ack.ok), error_code: ack && ack.error_code,
              description: safeSnippet(ack && ack.description)});
            return ack && ack.result && ack.result.message_id;
          }).catch(() => null);
        // v79 ack-first: ack is the FIRST subrequest issued (was
        // after member + 7 IG racers, نور: ack itself late).
        if (site !== "youtube") ackP = makeAck();
        const memberP = gateAllowed(env, msg.from && msg.from.id);
        // YT choice (نور 2026-12-19): EVERY YouTube video except
        // Shorts/live asks instantly — مقطع فيديو / بصمة صوتية /
        // ملف صوتي — in a separate message, and the server fetches
        // NOTHING (no probe, no resolve) until the tap, so the
        // choice decides what is fetched. Shorts/live: ack first,
        // direct video as before. Non-member: fall through so
        // Falix sends the join gate. Choice-send failure: fall
        // through to normal video.
        let ytP = null, ytGateOnly = false;
        // v87 Shorts/live: deliverYt directly (invEdge pair ->
        // helper, login/too_big/no-cand -> Falix pair) instead of
        // the generic ytStream-only race + forward. Member gate
        // preserved: non-member forwards with the ack adopted by
        // Falix for its join gate; member's ack is adopted by
        // deliverYt (ackIdIn), never a second ack.
        if (site === "youtube" && yt && isYtShortOrLive(text)) {
          ackP = makeAck(); // ack first, parallel with memberP
          const member0 = await memberP;
          ackId = await ackP;
          if (!member0) {
            forwarded = await forward(env, update, "non-member", ackId);
            if (!forwarded && ackId) await tg(env, "editMessageText", {
              chat_id: msg.chat.id, message_id: ackId,
              text: "حصلت مشكلة، جرّب تاني."}).catch(() => null);
            return;
          }
          const ytSent = await deliverYt(env, msg.chat.id,
            msg.message_id, yt[1], "video", msg.from, 0, ackId || null);
          if (ytSent && msg.from && msg.from.id)
            await gateFreeCall(env, "gate_note", msg.from.id);
          return; // deliverYt owns ack/cache/audio-button/fail
        }
        if (site === "youtube" && yt) {
          // v87 metadata card: oEmbed raced in parallel with the
          // member check (1500ms cap inside ytOEmbed).
          const metaP = ytOEmbed(yt[1]);
          const member0 = await memberP;
          // نور rule: NO media fetch before user choice. Non-member
          // gets the gate from Falix; resolving here would start
          // helper materialize before any choice exists.
          if (!member0) ytGateOnly = true;
          if (member0) {
            const meta = await metaP;
            const reply_markup = {inline_keyboard: [
              [{text: "🎬 مقطع فيديو",
                callback_data: `ytc:v:${yt[1]}:${msg.message_id}`}],
              [{text: "🎙 بصمة صوتية",
                callback_data: `ytc:o:${yt[1]}:${msg.message_id}`},
               {text: "🎵 ملف صوتي",
                callback_data: `ytc:a:${yt[1]}:${msg.message_id}`}],
            ]};
            let choice = null;
            if (meta && meta.thumbnail)
              choice = await tg(env, "sendPhoto", {
                chat_id: msg.chat.id, reply_to_message_id: msg.message_id,
                photo: meta.thumbnail, caption: ytChoiceCaption(meta),
                reply_markup}, 10000).catch(() => null);
            if (!choice || !choice.ok) // fallback: text choice
              choice = await tg(env, "sendMessage", {
                chat_id: msg.chat.id, reply_to_message_id: msg.message_id,
                text: ytChoiceCaption(meta), reply_markup});
            logEvent("fastpath_yt_choice",
              {ok: !!(choice && choice.ok), card: !!(meta && meta.thumbnail)});
            if (choice && choice.ok) return; // wait for tap
          }
        }
        if (site === "youtube") ackP = makeAck();
        if (site === "youtube" && yt)
          ytP = ytGateOnly ? Promise.resolve(null)
            : timed("ytStream", site, ytStream(env, yt[1]));
        // TikTok: keep BOTH racer promises. firstSendable alone
        // discarded the loser, so one bad signed URL (403/tiny from
        // edge egress) forced a slow Falix forward even though the
        // other resolver was already running — the 8-15s class.
        const ttPs = site === "tiktok" ? [
          timed("ttDirect", site, ttDirect(text)),
          timed("tikwm", site, tikwm(text, 1)),
          // v52 ttfast: mobile-UA duplicate page fetch staggered
          // 900ms — firing both page fetches at t=0 made them
          // compete; desktop usually wins ~1.4s, mobile only
          // matters when desktop is walled/slow.
          timed("ttDirectM", site, new Promise((r) =>
            setTimeout(r, 900)).then(() => ttDirect(text, "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1")))] : null;
        // FB/X keep both racer promises: firstSendable alone threw
        // the loser away, so one bad/oversize URL forced slow Falix.
        const fbOrig = fb ? ((text.match(/https?:\/\/[^\s]+/) || [])[0] ||
          "https://" + (fb[0].startsWith("fb.watch") ? fb[0]
            : "www." + fb[0])) : null;
        const candPs = fb ? [timed("fbEmbed", site, fbEmbed(fb[1], fbOrig)),
              timed("fbSiputzx", site, fbSiputzx(fb[1], fbOrig)),
              timed("fbCobalt", site, fbCobalt(env, fbOrig, fb[1]))]
          : xx ? [timed("fxTwitter", site, fxTwitter(xx[1])),
              timed("vxTwitter", site, vxTwitter(xx[1]))] : null;
        const isIgPhotoPost = !!(ig && /instagram\.com\/p\//.test(text));
        const igPhotoP = isIgPhotoPost
          ? timed("igPhoto", site, igPhoto(ig[1], env)) : null;
        const urlP = ig
          ? igRace([timed("kk", site, kk(ig[1])),
              timed("og", site, og(ig[1])),
              timed("uu", site, uu(ig[1])),
              timed("ee", site, igMirror("eeinstagram", ig[1])),
              timed("zz", site, igMirror("zzinstagram", ig[1])),
              timed("to", site, igMirror("toinstagram", ig[1])),
              timed("embed", site, igEmbed(ig[1]))], isIgPhotoPost ? 900 : 2500)
          : fb ? firstSendable(candPs, 6500)
          : tt ? firstSendable(ttPs, 4000)
          : xx ? firstSendable(candPs, 4500)
          : firstSendable([ytP], 30000); // ytpost headers=resolve+first byte
        // Ack runs parallel; delivery no longer waits its RTT.
        if (!ackP) ackP = makeAck();
        const cKey = isIgPhotoPost ? null : cacheKey(site, ig, fb, tt, xx, yt);
        const cacheP = timed("cache", site, cacheGet(env, cKey));
        const [member, cachedFid] = await Promise.all([memberP,
          Promise.race([cacheP, new Promise((r) => setTimeout(() => r(null), 400))])]); // cache never blocks resolve
        if (member && cachedFid) {
          const res = await tg(env, "sendVideo", {
            chat_id: msg.chat.id, video: cachedFid,
            caption: "@Dmanager_app", reply_to_message_id: msg.message_id,
            supports_streaming: true,
          });
          sent = !!(res && res.ok);
          if (sent) sentMsgId = res.result && res.result.message_id;
          logEvent("fastpath_send_video", {site, update_id: update.update_id,
            mode: "file_id-cache", ok: sent,
            error_code: res && res.error_code,
            description: safeSnippet(res && res.description)});
          if (!sent && typeof caches !== "undefined" && cKey)
            caches.default.delete("https://fileid.cache/" + cKey).catch(() => null);
        }
        const resolved = sent ? null : await urlP;
        const ttCand = (resolved && typeof resolved === "object") ? resolved : null;
        const url = ttCand ? ttCand.url : resolved;
        let mediaHost = null;
        try { mediaHost = url ? new URL(url).hostname : null; } catch {}
        logEvent("fastpath_resolve", {
          site,
          update_id: update.update_id,
          member,
          resolved: !!url,
          media_host: mediaHost,
        });
        if (!sent && member && !url && igPhotoP) {
          const photos = await igPhotoP.catch(() => null);
          if (photos && photos.length) {
            let okCount = 0;
            if (photos.length === 1) {
              const res = await tg(env, "sendDocument", {
                chat_id: msg.chat.id, document: photos[0],
                caption: "@Dmanager_app",
                reply_to_message_id: msg.message_id}, 15000)
                .catch(() => null);
              if (res && res.ok) { okCount = 1;
                sentMsgId = res.result && res.result.message_id; }
            } else {
              // Ordered albums (<=10/request): 20 photos = 2 calls,
              // not 20 sequential round-trips. Order preserved.
              for (let i = 0; i < photos.length; i += 10) {
                const batch = photos.slice(i, i + 10);
                const res = await tg(env, "sendMediaGroup", {
                  chat_id: msg.chat.id,
                  media: batch.map((u, j) => ({type: "document",
                    media: u,
                    ...(i === 0 && j === 0 ? {caption: "@Dmanager_app"} : {})})),
                  reply_to_message_id: msg.message_id}, 20000)
                  .catch(() => null);
                if (res && res.ok && Array.isArray(res.result)) {
                  okCount += res.result.length;
                  sentMsgId = res.result[res.result.length - 1].message_id;
                } else break;
              }
            }
            sent = okCount === photos.length;
            logEvent("fastpath_ig_photo", {site,
              update_id: update.update_id, count: photos.length,
              ok: okCount, mode: "document-ready-link"});
          }
        }
        if (!sent && member && url) {
          // Wide root (نور screen 23:30): 21.1MB reel. Telegram
          // URL-send cap is 20MB, so edge sendVideo failed after
          // Telegram fetched, then Falix re-resolved + downloaded
          // + uploaded 21MB on 0.25vCPU = ~11s. Fix at the edge:
          // size-probe first; <=19.5MB URL-send, >19.5MB fetch at
          // edge and multipart-upload (50MB cap) — Falix untouched.
          // One fetch decides + serves: headers give size; small ->
          // cancel + URL-send (Telegram fetches CDN), large/unknown
          // -> stream that same body to Telegram (no probe RTT, no
          // second download, download/upload overlap).
          let dl = null, size = 0;
          if (ttCand) {
            // Stream from edge (same egress that resolved it);
            // URL-send produced the 506-byte delivery. Try the
            // winning candidate first; on a PRE-UPLOAD failure
            // (403/tiny/non-video — nothing sent yet, so no
            // duplicate risk) fall to the other racer, which has
            // been running in parallel, instead of forwarding to
            // slow Falix. Upload failure itself never retries.
            const tried = new Set();
            let cand = ttCand;
            if (site === "youtube" && cand && cand.ready && cand.url &&
                cand.size > 0 && cand.size <= 19.5 * 1024 * 1024) {
              const res = await tg(env, "sendVideo", {
                chat_id: msg.chat.id, video: cand.url,
                caption: "@Dmanager_app",
                reply_to_message_id: msg.message_id,
                supports_streaming: true,
                ...(cand.duration ? {duration: Math.round(cand.duration)} : {}),
                ...(cand.width ? {width: cand.width} : {}),
                ...(cand.height ? {height: cand.height} : {}),
                ...(cand.thumbnail ? {thumbnail: cand.thumbnail} : {}),
              }, 25000).catch(() => null);
              sent = !!(res && res.ok);
              if (sent) { minted = mintedFileId(res);
                sentMsgId = res.result && res.result.message_id; }
              logEvent("fastpath_send_video", {site,
                update_id: update.update_id, mode: "yt-direct-url",
                size: cand.size, ok: sent,
                error_code: res && res.error_code,
                description: safeSnippet(res && res.description)});
              if (sent) cand = null;
            }
            for (let attempt = 0; attempt < 2 && cand && !sent; attempt++) {
              tried.add(cand.src);
              size = cand.size;
              let host = null;
              try { host = new URL(cand.url).hostname; } catch {}
              dl = null;
              // v28 TT speed: dims fetch ran SERIALLY after the
              // download headers (up to 4s on top of resolve+
              // stream = 13s class). Start it in parallel now.
              const ttT0 = Date.now();
              try {
                if (site === "youtube") dl = cand._dl || await fetchTunnel(cand.url, env);
                else {
                  // v52 ttfast: headers-only timeout for TT (was
                  // AbortSignal.timeout(20000) on the WHOLE body:
                  // a slow CDN aborted mid-stream -> Falix redo =
                  // 10s+ class). Stall watchdog bounds the body.
                  const ctl2 = new AbortController();
                  const ht = setTimeout(() => ctl2.abort(), 6000);
                  try {
                    dl = await fetch(cand.url, {
                    headers: {"user-agent": TT_UA,
                      referer: site === "facebook" ? "https://www.facebook.com/" : "https://www.tiktok.com/",
                      accept: "video/mp4,video/*;q=0.9,*/*;q=0.8",
                      "accept-encoding": "identity"},
                      signal: site === "tiktok" ? ctl2.signal
                        : AbortSignal.timeout(20000)});
                  } finally { clearTimeout(ht); }
                }
              } catch (err) {
                logEvent("fastpath_tt_download", {site,
                  update_id: update.update_id, src: cand.src, ok: false,
                  error: err && err.name ? err.name : "Error"});
              }
              const dlType = dl ? (dl.headers.get("content-type") || "") : "";
              const dlLen = dl ? Number(dl.headers.get("content-length") || 0) : 0;
              const dlOk = !!(dl && dl.ok && dl.body &&
                (dlLen === 0 || dlLen >= 10240) &&
                dlLen <= 49 * 1024 * 1024 &&
                (!dlType || dlType.startsWith("video/") ||
                 dlType === "application/octet-stream"));
              logEvent("fastpath_tt_download", {site,
                update_id: update.update_id, media_host: host,
                src: cand.src, status: dl && dl.status, size: dlLen,
                claimed: cand.size || 0, type: dlType.slice(0, 40),
                ok: dlOk});
              if (!dlOk) {
                if (dl && dl.body) dl.body.cancel().catch(() => null);
                cand = null;
                if (attempt === 0 && (ttPs || candPs)) {
                  const rest = await Promise.race([
                    Promise.all(ttPs || candPs), new Promise((r) =>
                      setTimeout(() => r([]), 4000))]);
                  const alt = rest.find((c) => c &&
                    (typeof c === "object" ? c.url : c) !== ttCand.url &&
                    !(typeof c === "object" && tried.has(c.src))) || null;
                  cand = alt ? (typeof alt === "object" ? alt
                    : {url: alt, size: 0, src: "alt"}) : null;
                }
                continue;
              }
              if (site === "tiktok" && cand && !cand.width) {
                const pk = await peekDims(dl);
                dl = pk.dl;
                if (pk.dims) cand = {...cand, ...pk.dims};
                logEvent("fastpath_tt_dims", {src: cand.src,
                  width: cand.width || 0, height: cand.height || 0,
                  duration: cand.duration || 0,
                  peek_ms: pk.peek_ms, peek_bytes: pk.peek_bytes});
              }
              try {
                const {res, seen} = await sendMultipartStream(
                  env, msg.chat.id, msg.message_id, dl, size,
                  dlLen, "video", cand,
                  site === "youtube" ? 180000 : 60000, false,
                  site === "youtube" ? 0 : 12000, // YT: no stall-kill; TT 12s
                  site === "tiktok" ? 262144 : 0);
                sent = !!(res && res.ok && seen >= 10240);
                if (sent) { minted = mintedFileId(res);
                  sentMsgId = res && res.result && res.result.message_id; }
                logEvent("fastpath_tt_stage", {site, src: cand.src,
                  dl_upload_ms: Date.now() - ttT0, size: seen});
                logEvent("fastpath_send_video", {site,
                  update_id: update.update_id, media_host: host,
                  mode: "multipart-stream-tt", size: seen, ok: sent,
                  src: cand.src, error_code: res && res.error_code,
                  description: safeSnippet(res && res.description)});
              } catch (err) {
                logEvent("fastpath_multipart_error", {site,
                  update_id: update.update_id, src: cand.src,
                  error: err && err.name ? err.name : "Error"});
              }
              break; // upload attempted: never re-send (duplicate risk)
            }
          } else for (let attempt = 0; attempt < 2 && !sent; attempt++) {
            const curUrl = attempt === 0 ? url : await Promise.race([
              Promise.all(candPs || []),
              new Promise((r) => setTimeout(() => r([]), 2000))])
              .then((all) => {
                const c = all.find((u) => u &&
                  (typeof u === "object" ? u.url : u) !== url);
                return c ? (typeof c === "object" ? c.url : c) : null;
              });
            if (!curUrl) break;
            dl = null; size = 0;
            if (site === "instagram") {
              // Frozen baseline restore: no serial size probe on
              // IG (probe RTT sat before every URL-send). Send
              // ready-link immediately; >20MB failure falls to
              // Falix forward as in the original 2s method.
              const sendT0 = Date.now();
              const res = await tg(env, "sendVideo", {
                chat_id: msg.chat.id, video: curUrl,
                caption: "@Dmanager_app", reply_to_message_id: msg.message_id,
                supports_streaming: true,
              }, 25000).catch(() => null);
              sent = !!(res && res.ok); if (sent) minted = mintedFileId(res);
              logEvent("fastpath_send_video", {site,
                update_id: update.update_id, media_host: mediaHost,
                mode: "ig-ready-link", ok: sent, dt_ms: Date.now() - sendT0,
                error_code: res && res.error_code,
                description: safeSnippet(res && res.description)});
              break;
            }
            try {
            // 1-byte range probe: total from content-range, no full
            // GET started/cancelled on every small video (that RTT +
            // CDN spin-up sat in the critical path of every send).
            const probe = await fetch(curUrl, {
              headers: {range: "bytes=0-0"},
              signal: AbortSignal.timeout(4000),
            });
            const cr = probe.headers.get("content-range") || "";
            size = Number((cr.match(/\/(\d+)$/) || [])[1] || 0);
            if (!size && probe.status === 200)
              size = Number(probe.headers.get("content-length") || 0);
            if (probe.body) probe.body.cancel().catch(() => null);
            if (size > 19.5 * 1024 * 1024 && size <= 49 * 1024 * 1024)
              dl = await fetch(curUrl, {signal: AbortSignal.timeout(20000)});
          } catch {}
          if (!ttCand) logEvent("fastpath_size", {site,
            update_id: update.update_id, media_host: mediaHost, size});
          // Tiny probed total = error page (506-byte class): never
          // send it; fall through to Falix forward below.
          if (!ttCand && size > 0 && size < 10240) {
            logEvent("fastpath_tiny_rejected", {site,
              update_id: update.update_id, media_host: mediaHost, size});
          } else if (!ttCand && size <= 19.5 * 1024 * 1024) {
            // size 0 = probe unknown: speculative URL-send (most
            // IG/FB are <20MB); failure falls to forward below.
            const res = await tg(env, "sendVideo", {
              chat_id: msg.chat.id, video: curUrl,
              caption: "@Dmanager_app", reply_to_message_id: msg.message_id,
              supports_streaming: true,
            });
            sent = !!(res && res.ok); if (sent) minted = mintedFileId(res);
            logEvent("fastpath_send_video", {site, update_id: update.update_id,
              media_host: mediaHost, mode: "url", size, ok: sent,
              error_code: res && res.error_code,
              description: safeSnippet(res && res.description)});
          } else if (!ttCand && dl && dl.ok && dl.body && size <= 49 * 1024 * 1024) {
            try {
              const {res, seen} = await sendMultipartStream(
                env, msg.chat.id, msg.message_id, dl, size);
              sent = !!(res && res.ok && seen >= 10240); if (sent) minted = mintedFileId(res);
              logEvent("fastpath_send_video", {site,
                update_id: update.update_id, media_host: mediaHost,
                mode: "multipart-stream", size: seen, ok: sent,
                error_code: res && res.error_code,
                description: safeSnippet(res && res.description)});
            } catch (err) {
              logEvent("fastpath_multipart_error", {site,
                update_id: update.update_id,
                error: err && err.name ? err.name : "Error"});
            }
          }
            if (!candPs) break; // IG: single candidate, frozen path
          }
        }
        ackId = await ackP;
        if (!sent) {
          const reason = !member ? "non-member" : (!url ? "no-media-url" : "send-video-failed");
          // ackfix (youtube only, IG frozen): no ack adoption by
          // Falix; edge deletes its own ack after forward accepts.
          forwarded = await forward(env, update, reason,
            site === "youtube" ? null : ackId);
          if (forwarded && site === "youtube" && ackId)
            await deleteAck(env, msg.chat.id, ackId);
        }
      } catch (err) {
        logEvent("fastpath_error", {
          site,
          update_id: update.update_id,
          sent,
          error: err && err.name ? err.name : "Error",
          message: safeSnippet(err && err.message),
        });
        if (!ackId && ackP) ackId = await ackP.catch(() => null);
        if (!sent && !forwarded) {
          forwarded = await forward(env, update, "edge-error",
            site === "youtube" ? null : ackId);
          if (forwarded && site === "youtube" && ackId)
            await deleteAck(env, msg.chat.id, ackId);
        }
      }
      if (sent && minted)
        await cachePut(env, cacheKey(site, ig, fb, tt, xx, yt), minted, 0);
      if (sent && msg.from && msg.from.id)
        await gateFreeCall(env, "gate_note", msg.from.id);
      if (sent && site === "youtube" && yt)
        await addAudioButton(env, msg.chat.id, sentMsgId, yt[1],
          msg.message_id);
      if (ackId && sent) {
        const okDel = await deleteAck(env, msg.chat.id, ackId);
        logEvent("fastpath_ack_delete", {
          site,
          update_id: update.update_id,
          ok: okDel,
        });
      } else if (ackId && !sent && !forwarded) {
        // Never leave the user with an ack that silently disappears:
        // if Falix did not accept the fallback, turn it into a failure.
        const edit = await tg(env, "editMessageText", {
          chat_id: msg.chat.id,
          message_id: ackId,
          text: "حصلت مشكلة، جرّب تاني.",
        }).catch(() => null);
        logEvent("fastpath_ack_failure_edit", {
          site,
          update_id: update.update_id,
          ok: !!(edit && edit.ok),
          error_code: edit && edit.error_code,
          description: safeSnippet(edit && edit.description),
        });
      }
    })());
    return new Response("ok"); // ack Telegram webhook immediately
  },
};
