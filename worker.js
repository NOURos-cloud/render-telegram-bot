// Telegram Public-OSINT Bot — Cloudflare Worker candidate v1 (2026-12-23)
// Public data only. No leaks, no private chats, no phone/location unless
// the person publicly posted it (bio or indexed public message, sourced).
// Ideas adapted (not copied) from open-source research: Telerecon,
// Telepathy, tgsint-bot, Maigret, SangMata-style history tracking.
export const VERSION = "tg-osint-v24-clean-report-20261224";

// ---------- pure helpers (tested) ----------
export function parseUsername(text) {
  if (!text) return null;
  const m = String(text).trim().match(/^(?:https?:\/\/)?(?:t\.me\/|telegram\.me\/)?@?([A-Za-z][A-Za-z0-9_]{3,31})\/?$/);
  if (!m) return null;
  const u = m[1];
  if (/^(start|help|about|stats)$/i.test(u)) return null;
  return u;
}
export function extractLinks(text) {
  if (!text) return [];
  const out = new Set();
  for (const m of String(text).matchAll(/https?:\/\/[^\s<>"')]+/gi)) out.add(m[0].replace(/[.,;]+$/, ""));
  for (const m of String(text).matchAll(/(?:^|\s)@([A-Za-z][A-Za-z0-9_]{3,31})/g)) out.add("https://t.me/" + m[1]);
  return [...out].slice(0, 20);
}
// Phone/location ONLY from text the person publicly posted; caller labels source.
export function extractPublicContacts(text) {
  if (!text) return { phones: [], locations: [] };
  const phones = new Set();
  for (const m of String(text).matchAll(/(?:\+|00)\d[\d\s\-()]{7,17}\d|\b01[0125](?:[\s\-]?\d){8}\b/g)) {
    const n = normalizePhone(m[0]);
    if (n) phones.add(n.e164);
  }
  const locations = [];
  for (const m of String(text).matchAll(/(?:📍|location\s*:|العنوان\s*:|من\s+)([^\n,،]{2,40})/gi))
    locations.push(m[1].trim());
  return { phones: [...phones].slice(0, 5), locations: locations.slice(0, 5) };
}
export function snapshotOf(chat, photoCount) {
  return {
    id: chat.id, type: chat.type,
    name: [chat.first_name, chat.last_name].filter(Boolean).join(" ") || chat.title || "",
    username: chat.username || "",
    usernames: chat.active_usernames || (chat.username ? [chat.username] : []),
    bio: chat.bio || chat.description || "",
    photoCount: photoCount ?? null,
    isBot: !!chat.is_bot,
  };
}
export function diffSnapshots(prev, cur) {
  if (!prev) return ["أول رصد في الفهرس"];
  const out = [];
  if (prev.name !== cur.name) out.push(`الاسم: «${prev.name}» ← «${cur.name}»`);
  if (prev.username !== cur.username) out.push(`اليوزر: @${prev.username} ← @${cur.username}`);
  if (prev.bio !== cur.bio) out.push("النبذة تغيّرت");
  if (prev.photoCount !== cur.photoCount) out.push(`عدد الصور: ${prev.photoCount} ← ${cur.photoCount}`);
  return out;
}
export function activityStats(messages) {
  const hours = Array(24).fill(0); const chats = new Map();
  const texts = new Set(); let replies = 0, mentions = 0, stickers = 0;
  let firstTs = null, lastTs = null;
  for (const m of messages) {
    hours[new Date(m.ts * 1000).getUTCHours()]++;
    chats.set(m.chat_title || String(m.chat_id), (chats.get(m.chat_title || String(m.chat_id)) || 0) + 1);
    if (m.reply_to) replies++;
    if (m.mentions) mentions += m.mentions;
    if (m.sticker_set) stickers++;
    if (m.text) texts.add(String(m.text).trim().toLowerCase());
    if (m.ts) { firstTs = firstTs == null ? m.ts : Math.min(firstTs, m.ts);
      lastTs = lastTs == null ? m.ts : Math.max(lastTs, m.ts); }
  }
  const peak = hours.indexOf(Math.max(...hours));
  const total = messages.length;
  const pct = n => total ? Math.round(n / total * 10000) / 100 : 0;
  return { total, peakHourUTC: total ? peak : null,
    topChats: [...chats.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8),
    chatCount: chats.size, replies, mentions, stickers,
    diversityPct: pct(texts.size), replyPct: pct(replies),
    firstDate: firstTs ? new Date(firstTs * 1000).toISOString().slice(0, 10) : "",
    lastDate: lastTs ? new Date(lastTs * 1000).toISOString().slice(0, 10) : "" };
}

// ---------- public Telegram index (QuSou API, verified live 2026-12-24) ----------
// tgfind search 404/API 403, TGStat 403 (Cloudflare), Telemetr search 404.
// QuSou /api/search works anonymously (80/day, cached 6h here): q=@username
// returns exact profile + public posts mentioning it. A person's channel/
// group SUBSCRIPTIONS are not public on Telegram; this shows only public
// mentions/posts in indexed public channels/groups, NSFW filtered out.
export function filterQuSouHits(hits, username) {
  const u = username.toLowerCase();
  const seen = new Set(); const out = [];
  for (const h of hits || []) {
    if (h.nsfw) continue;
    const hu = String(h.username || "").toLowerCase();
    const text = String(h.text || "");
    const exact = hu === u || text.toLowerCase().includes("@" + u) ||
      String(h.title || "").toLowerCase().includes("@" + u);
    if (!exact) continue;
    const key = hu + "|" + (h.link || "");
    if (seen.has(key)) continue; seen.add(key);
    out.push({ username: h.username || "", title: h.title || "",
      members: h.member_count || 0, date: (h.date || "").slice(0, 10),
      link: h.link || "", snippet: text.replace(/\s+/g, " ").slice(0, 160),
      isProfile: hu === u });
    if (out.length >= 8) break;
  }
  return out;
}
export async function fetchQuSou(env, username, fetchImpl = fetch) {
  const key = "qusou:" + username.toLowerCase();
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 21600000) return cached.hits;
  const r = await fetchImpl("https://qusou.app/api/search?q=" +
    encodeURIComponent("@" + username) + "&per_page=20",
    { headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot)" },
      signal: AbortSignal.timeout(9000) }).catch(() => null);
  if (!r?.ok) return [];
  const data = await r.json().catch(() => null);
  const hits = filterQuSouHits(data?.hits, username);
  await kvPut(env, key, { ts: Date.now(), hits }).catch(() => null);
  return hits;
}
// ---------- TGStat public index (organized data + buttons, no raw links) ----------
// TGStat's full posts API needs a paid token (money rule: never). Public,
// precise alternative: exact-@username indexed TGStat pages via public web
// search + QuSou public mentions, grouped by channel/chat, plus direct
// TGStat buttons (search / channel page / chat page) for the full index.
export function tgstatButtons(username) {
  const u = String(username).replace(/^@/, "");
  return [
    [{ text: "📊 TGStat: بحث المنشورات", url: "https://tgstat.com/search?query=" + encodeURIComponent("@" + u) },
     { text: "📈 Telemetr: بحث", url: "https://telemetr.io/en/search?query=" + encodeURIComponent("@" + u) }],
    [{ text: "📢 TGStat: القناة", url: `https://tgstat.com/channel/@${u}` },
     { text: "💬 TGStat: الجروب", url: `https://tgstat.com/chat/@${u}` }],
  ];
}
export function filterTgstatResults(results, username) {
  const u = username.toLowerCase();
  const seen = new Set(); const out = [];
  for (const r of results || []) {
    let host = "", path = "";
    try { const x = new URL(r.url); host = x.hostname; path = x.pathname; } catch { continue; }
    const source = /(^|\.)tgstat\.com$/i.test(host) ? "TGStat"
      : /(^|\.)telemetr\.io$/i.test(host) ? "Telemetr" : null;
    if (!source) continue;
    const hay = `${r.title || ""} ${r.snippet || ""} ${path}`.toLowerCase();
    if (!hay.includes("@" + u) && !path.toLowerCase().includes("/@" + u) &&
        !path.toLowerCase().endsWith("-" + u)) continue;
    const key = host + path.toLowerCase();
    if (seen.has(key)) continue; seen.add(key);
    const kind = path.includes("/chat/") ? "جروب" : path.includes("/channel") ? "قناة" : "صفحة";
    out.push({ source, kind, title: String(r.title || "").replace(/\s*[—|-]\s*(TGStat|Telemetr).*$/i, "").slice(0, 100),
      snippet: String(r.snippet || "").slice(0, 180), url: r.url });
    if (out.length >= 6) break;
  }
  return out;
}
export function buildTgstatReport(username, tgstatHits, mentions, page = null, webMentions = [], crawler = [], tgden = []) {
  const L = [`📊 فهرس تيليجرام العام — @${username}`, ""];
  if (page) {
    L.push("👤 الحساب:");
    if (page.name) L.push(`• الاسم: ${page.name}`);
    if (page.kind) L.push(`• النوع: ${page.kind}${page.extra ? " — " + page.extra : ""}`);
    if (page.bio) L.push(`• النبذة: ${page.bio.slice(0, 300)}`);
    L.push("");
  }
  const channels = (mentions || []).filter(h => !h.isProfile);
  if (channels.length) {
    L.push("📢 قنوات/جروبات عامة ذكرته أو ظهر فيها كلامه:");
    for (const h of channels.slice(0, 6)) {
      L.push(`• ${h.title || "@" + h.username} (@${h.username})` +
        (h.members ? ` — ${h.members} عضو` : "") + (h.date ? ` — ${h.date}` : ""));
      if (h.snippet) L.push(`  «${h.snippet}»`);
    }
    L.push("");
  }
  if (tgstatHits?.length) {
    L.push("🗂️ صفحات TGStat/Telemetr المفهرسة لليوزر:");
    for (const h of tgstatHits) {
      L.push(`• ${h.source} — ${h.kind}: ${h.title}`);
      if (h.snippet) L.push(`  ${h.snippet}`);
    }
    L.push("");
  }
  const web = (webMentions || []).filter(r =>
    `${r.title || ""} ${r.snippet || ""}`.toLowerCase().includes("@" + username.toLowerCase()));
  if (web.length) {
    L.push("🌐 ذكر عام مفهرس:");
    for (const r of web.slice(0, 5)) {
      L.push(`• ${String(r.title || "").slice(0, 100)}`);
      if (r.snippet) L.push(`  ${String(r.snippet).slice(0, 180)}`);
    }
    L.push("");
  }
  if (crawler?.length) {
    L.push("🕷️ ChatCrawler — منشورات/قنوات مفهرسة:");
    for (const c of crawler) L.push(`• ${c.kind}: ${c.title}`);
    L.push("");
  }
  if (tgden?.length) { L.push("🔍 tgden:"); for (const t of tgden) L.push("• " + t.slice(0, 220)); L.push(""); }
  if (!channels.length && !tgstatHits?.length && !web.length && !crawler?.length && !tgden?.length)
    L.push("لا ذكر عام مفهرس لليوزر ده لحد دلوقتي.", "");
  L.push("ℹ️ بيظهر الكلام والذكر العام المفهرس بس؛ الانضمام الصامت والتفاعل بالاسم ما بيظهروش.");
  return L.join("\n");
}
export async function fetchChatCrawler(env, username, fetchImpl = fetch) {
  const key = "chatcrawler:" + username.toLowerCase();
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 21600000) return cached.results;
  const r = await fetchImpl("https://chatcrawler.app/mcp", {
    method: "POST",
    headers: { "content-type": "application/json",
      accept: "application/json, text/event-stream" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name: "search", arguments: { query: "@" + username } } }),
    signal: AbortSignal.timeout(12000) }).catch(() => null);
  if (!r?.ok) return [];
  const data = await r.json().catch(() => null);
  const all = data?.result?.structuredContent?.results || [];
  const u = username.toLowerCase();
  const results = all.filter(x =>
    String(x.title || "").toLowerCase().includes("@" + u)).slice(0, 6)
    .map(x => ({ title: String(x.title || "").slice(0, 220),
      kind: String(x.id || "").startsWith("post:") ? "منشور" : "قناة/جروب" }));
  await kvPut(env, key, { ts: Date.now(), results }).catch(() => null);
  return results;
}
export async function fetchFunstat(env, username, section = "stats", fetchImpl = fetch) {
  if (!env.FUNSTAT_TOKEN) return null;
  const cacheKey = "funstat:" + section + ":" + username.toLowerCase();
  const cached = await kvGet(env, cacheKey).catch(() => null);
  if (cached && Date.now() - cached.ts < 86400000) return cached.data;
  const headers = { authorization: "Bearer " + env.FUNSTAT_TOKEN };
  const base = "https://telelog.org/api/v1/";
  const rr = await fetchImpl(base + "users/resolve_username?username=" +
    encodeURIComponent(username), { headers, signal: AbortSignal.timeout(10000) })
    .catch(() => null);
  if (!rr?.ok) return null;
  const resolved = await rr.json().catch(() => null);
  const id = resolved?.data?.id || resolved?.data?.user_id || resolved?.id;
  if (!id) return null;
  const paths = { stats: "stats", groups: "groups", messages: "messages",
    names: "names", usernames: "usernames", stickers: "stickers",
    gifts: "gifts_relation", common: "common_groups_stat" };
  const r = await fetchImpl(base + "users/" + id + "/" + (paths[section] || "stats"),
    { headers, signal: AbortSignal.timeout(12000) }).catch(() => null);
  if (!r?.ok) return null;
  const data = await r.json().catch(() => null);
  if (data) await kvPut(env, cacheKey, { ts: Date.now(), data }).catch(() => null);
  return data;
}
export function formatFunstat(data) {
  const d = data?.data ?? data;
  if (!d) return "";
  const rows = [];
  const walk = (v, k, depth) => {
    if (rows.length >= 40 || depth > 3 || v == null) return;
    if (Array.isArray(v)) { v.slice(0, 12).forEach((x, i) => walk(x, k + " " + (i + 1), depth + 1)); return; }
    if (typeof v === "object") { for (const [kk, vv] of Object.entries(v)) walk(vv, kk, depth + 1); return; }
    rows.push(`• ${k}: ${String(v).slice(0, 180)}`);
  };
  walk(d, "", 0);
  return rows.length ? "🦅 Funstat/Telelog:\n" + rows.join("\n") : "";
}
export async function fetchTgden(env, username, fetchImpl = fetch) {
  const r = await fetchImpl("https://tgden.com/api/mcp", { method: "POST",
    headers: { "content-type": "application/json", accept: "application/json, text/event-stream" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name: "search_telegram", arguments: { query: "@" + username, limit: 6 } } }),
    signal: AbortSignal.timeout(10000) }).catch(() => null);
  if (!r?.ok) return [];
  const d = await r.json().catch(() => null);
  const text = d?.result?.content?.map(x => x.text || "").join("\n") || "";
  try { const j = JSON.parse(text);
    return (j.items || []).slice(0, 6).map(x =>
      [x.title || x.name || x.username, x.username ? "@" + x.username : "",
       x.members || x.subscribers ? (x.members || x.subscribers) + " عضو" : ""]
      .filter(Boolean).join(" — "));
  } catch { return []; }
}
export async function lookupTgstat(env, username, fetchImpl = fetch) {
  const [web1, web2, web3, mentions, page, crawler, tgden] = await Promise.all([
    searchPublicWeb(env, `site:tgstat.com "@${username}"`, fetchImpl).catch(() => []),
    searchPublicWeb(env, `site:telemetr.io "@${username}"`, fetchImpl).catch(() => []),
    searchPublicWeb(env, `"@${username}" telegram`, fetchImpl).catch(() => []),
    fetchQuSou(env, username, fetchImpl).catch(() => []),
    fetchTmePage(env, username, fetchImpl).catch(() => null),
    fetchChatCrawler(env, username, fetchImpl).catch(() => []),
    fetchTgden(env, username, fetchImpl).catch(() => []),
  ]);
  const hits = filterTgstatResults([...web1, ...web2], username);
  // Data only: no link buttons, no raw URLs (نور's explicit rule).
  return { text: buildTgstatReport(username, hits, mentions, page, web3, crawler, tgden) };
}
// ---------- value-first presentation: buttons, not raw URL dumps ----------
export function linkButtons(pairs) {
  const rows = [];
  for (let i = 0; i < pairs.length; i += 2)
    rows.push(pairs.slice(i, i + 2).map(([text, url]) => ({ text, url })));
  return rows;
}
export function mergeKeyboard(...rowSets) {
  return { inline_keyboard: rowSets.flat().filter(r => r && r.length) };
}
function stripTags(t) {
  return String(t || "").replace(/<[^>]+>/g, " ")
    .replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&")
    .replace(/\s+/g, " ").trim();
}
// Actual public web results (title + snippet), parsed from Bing HTML.
// Verified fetchable 2026-12-24; DDG html returned no results, Reddit 403.
export function parseBingResults(html, limit = 5) {
  const out = [];
  for (const block of String(html || "").split(/<li class="b_algo"/).slice(1)) {
    const a = block.match(/<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/);
    if (!a) continue;
    const snip = block.match(/<p[^>]*>([\s\S]*?)<\/p>/);
    let url = a[1].replace(/&amp;/g, "&");
    const u = url.match(/[?&]u=a1([^&]+)/);
    if (u) { try { url = atob(u[1].replace(/-/g, "+").replace(/_/g, "/")); } catch {} }
    out.push({ title: stripTags(a[2]).slice(0, 120), url,
      snippet: stripTags(snip?.[1] || "").slice(0, 220) });
    if (out.length >= limit) break;
  }
  return out;
}
export async function searchPublicWeb(env, query, fetchImpl = fetch) {
  const key = "websearch:" + query.toLowerCase().slice(0, 120);
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 86400000) return cached.results;
  const r = await fetchImpl("https://www.bing.com/search?q=" +
    encodeURIComponent(query) + "&count=10",
    { headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot)" },
      signal: AbortSignal.timeout(8000) }).catch(() => null);
  const results = r?.ok ? parseBingResults(await r.text().catch(() => "")) : [];
  if (results.length) await kvPut(env, key, { ts: Date.now(), results }).catch(() => null);
  return results;
}

// ---------- phone public search (displayed/input numbers only) ----------
// Longest-prefix country-code match (e.g. +963 Syria, never "+96").
const COUNTRY_CODES = {
  "963": "سوريا", "962": "الأردن", "961": "لبنان", "964": "العراق",
  "965": "الكويت", "966": "السعودية", "967": "اليمن", "968": "عُمان",
  "970": "فلسطين", "971": "الإمارات", "972": "فلسطين", "973": "البحرين",
  "974": "قطر", "218": "ليبيا", "216": "تونس", "213": "الجزائر",
  "212": "المغرب", "249": "السودان", "880": "بنغلاديش", "977": "نيبال",
  "234": "نيجيريا", "254": "كينيا", "251": "إثيوبيا", "351": "البرتغال",
  "20": "مصر", "90": "تركيا", "44": "بريطانيا", "49": "ألمانيا",
  "33": "فرنسا", "39": "إيطاليا", "34": "إسبانيا", "31": "هولندا",
  "46": "السويد", "47": "النرويج", "45": "الدنمارك", "41": "سويسرا",
  "43": "النمسا", "32": "بلجيكا", "30": "اليونان", "91": "الهند",
  "92": "باكستان", "62": "إندونيسيا", "60": "ماليزيا", "65": "سنغافورة",
  "81": "اليابان", "82": "كوريا الجنوبية", "86": "الصين", "61": "أستراليا",
  "55": "البرازيل", "52": "المكسيك", "27": "جنوب أفريقيا", "98": "إيران",
  "93": "أفغانستان", "94": "سريلانكا", "66": "تايلاند", "84": "فيتنام",
  "63": "الفلبين", "7": "روسيا/كازاخستان", "1": "أمريكا/كندا",
};
export function splitCountryCode(digits) {
  for (const len of [3, 2, 1]) {
    const code = digits.slice(0, len);
    if (COUNTRY_CODES[code] && digits.length - len >= 7)
      return { code, name: COUNTRY_CODES[code], national: digits.slice(len) };
  }
  return { code: "", name: "", national: digits };
}
export function normalizePhone(raw) {
  if (!raw) return null;
  let d = String(raw).replace(/[^\d+]/g, "");
  if (d.startsWith("+")) d = d.slice(1);
  else if (d.startsWith("00")) d = d.slice(2);
  else if (/^01[0125]\d{8}$/.test(d)) d = "20" + d.slice(1); // Egypt local
  else if (/^1[0125]\d{8}$/.test(d)) d = "20" + d;
  if (!/^\d{10,15}$/.test(d)) return null;
  const carriers = { "2010": "Vodafone مصر", "2011": "Etisalat مصر (e&)",
    "2012": "Orange مصر", "2015": "WE مصر" };
  const cc = splitCountryCode(d);
  const eg = cc.code === "20" && d.length === 12;
  const local = cc.code && cc.national.length <= 10 ? "0" + cc.national : "";
  return { digits: d, e164: "+" + d, local, national: cc.national,
    countryCode: cc.code,
    country: cc.code ? `${cc.name} (+${cc.code})` : "غير معروفة من الكود",
    carrier: eg ? (carriers[d.slice(0, 4)] || "مشغّل مصري غير معروف من البادئة") : "" };
}
export function phoneVariants(ph) {
  return [...new Set([ph.e164, ph.digits, ph.local, ph.national,
    ph.countryCode && ph.national ? `+${ph.countryCode} ${ph.national}` : ""]
    .filter(Boolean))];
}
// Keep only results that actually mention the number (any format);
// Bing otherwise returns irrelevant pages (e.g. Microsoft homepage).
export function filterPhoneResults(results, ph) {
  const needles = phoneVariants(ph).map(v => v.replace(/\D/g, ""))
    .filter(v => v.length >= 7);
  return (results || []).filter(r => {
    const hay = `${r.title || ""} ${r.snippet || ""} ${r.url || ""}`
      .replace(/\D/g, "");
    return needles.some(n => hay.includes(n));
  }).slice(0, 3);
}
export function parsePhoneInput(text) {
  const t = String(text || "").trim();
  const m = t.match(/^\/(?:phone|num|رقم)\s+(.+)$/i) || t.match(/^phone:\s*(.+)$/i);
  const cand = m ? m[1] : t;
  if (!m && !/^[+()\d][\d\s\-()]{8,20}$/.test(cand)) return null;
  return normalizePhone(cand);
}
export function phoneSearchLinks(ph) {
  const exact = phoneVariants(ph).map(x => '"' + x + '"').join(" OR ");
  const q = encodeURIComponent(exact);
  return [
    ["واتساب", `https://wa.me/${ph.digits}`],
    ["تيليجرام", `https://t.me/+${ph.digits}`],
    ["Google", `https://www.google.com/search?q=${q}`],
    ["GetContact", `https://www.getcontact.com/search?phoneNumber=${ph.digits}`],
  ];
}
export function buildPhoneReport(ph, source = "") {
  const L = [`📱 بحث رقم معروض/مُدخل: ${ph.e164}`];
  if (source) L.push(`• المصدر: ${source}`);
  if (ph.local) L.push(`• الصيغة المحلية: ${ph.local}`);
  L.push(`• الدولة من الكود: ${ph.country}`);
  if (ph.carrier) L.push(`• المشغّل الأصلي من البادئة: ${ph.carrier} (قد يتغير مع نقل الرقم بين الشبكات)`);
  return L.join("\n");
}
export function phoneButtons(ph) { return linkButtons(phoneSearchLinks(ph)); }
export async function lookupPhone(env, ph, source = "") {
  const exact = phoneVariants(ph).map(x => '"' + x + '"').join(" OR ");
  const raw = await searchPublicWeb(env, exact).catch(() => []);
  const results = filterPhoneResults(raw, ph);
  let text = buildPhoneReport(ph, source);
  text += results.length
    ? "\n\n🌍 ذكر عام مفهرس للرقم:\n" + results.map((r, i) =>
        `${i + 1}. ${r.title}${r.snippet ? "\n   " + r.snippet.slice(0, 140) : ""}`).join("\n")
    : "\n\n🌍 لا ذكر عام مفهرس للرقم في البحث العام.";
  return { text: text.slice(0, 3900), buttons: phoneButtons(ph),
    resultButtons: linkButtons(results.map((r, i) => [`🌍 نتيجة ${i + 1}`, r.url])) };
}

// ---------- Legal breach/email check (HIBP public list + public web) ----------
// Account-level breach lookup needs the owner's own check on official sites
// (buttons below); we only use HIBP's public breach catalogue by domain and
// public-web results for an email the owner enters / that is publicly posted.
export function parseEmailInput(text) {
  const m = String(text || "").trim()
    .match(/^(?:\/(breach|email)\s+)?([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})$/i);
  if (!m) return null;
  return { mode: (m[1] || "email").toLowerCase(), email: m[2].toLowerCase(),
    domain: m[2].toLowerCase().split("@")[1] };
}
export function normalizeBreach(b) {
  return { name: b?.Title || b?.Name || "", domain: b?.Domain || "",
    date: (b?.BreachDate || "").slice(0, 10), count: b?.PwnCount ?? null,
    classes: Array.isArray(b?.DataClasses) ? b.DataClasses.slice(0, 8) : [],
    verified: !!b?.IsVerified };
}
export function buildBreachReport(email, domain, breaches) {
  const L = [`🛡️ فحص تسريب: ${email}`];
  if (breaches?.length) {
    L.push(`• دومين ${domain} ظهر في ${breaches.length} تسريب معروف (قائمة HIBP العامة):`);
    for (const b of breaches.slice(0, 10))
      L.push(`  ⚠️ ${b.name}${b.date ? " (" + b.date + ")" : ""}` +
        `${b.count ? " — " + Number(b.count).toLocaleString("en") + " حساب" : ""}` +
        `${b.classes.length ? "\n     بيانات: " + b.classes.join("، ") : ""}`);
    L.push("• ده عن الدومين نفسه، مش تأكيد إن بريدك كان جواه. التأكيد من الأزرار الرسمية تحت.");
  } else if (breaches) L.push(`• دومين ${domain} مش ظاهر في قائمة تسريبات HIBP العامة.`);
  else L.push("• تعذّر جلب قائمة HIBP دلوقتي — جرّب الأزرار الرسمية تحت.");
  return L.join("\n").slice(0, 3900);
}
export function breachButtons() {
  return linkButtons([
    ["🛡️ Have I Been Pwned", "https://haveibeenpwned.com/"],
    ["🦊 Firefox Monitor", "https://monitor.mozilla.org/"],
    ["🔑 Google Password Checkup", "https://passwords.google.com/checkup"],
  ]);
}
export async function fetchDomainBreaches(env, domain, fetchImpl = fetch) {
  const key = "breaches:" + domain;
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 7 * 86400000) return cached.breaches;
  const r = await fetchImpl("https://haveibeenpwned.com/api/v3/breaches?domain=" +
    encodeURIComponent(domain),
    { headers: { "user-agent": "LightEyeBot" },
      signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (!r?.ok) return null;
  const data = await r.json().catch(() => null);
  if (!Array.isArray(data)) return null;
  const breaches = data.map(normalizeBreach);
  await kvPut(env, key, { ts: Date.now(), breaches }).catch(() => null);
  return breaches;
}
export async function lookupEmail(env, parsed, fetchImpl = fetch) {
  const [breaches, results] = await Promise.all([
    fetchDomainBreaches(env, parsed.domain, fetchImpl).catch(() => null),
    parsed.mode === "email"
      ? searchPublicWeb(env, '"' + parsed.email + '"', fetchImpl).catch(() => [])
      : Promise.resolve([]),
  ]);
  let text = buildBreachReport(parsed.email, parsed.domain, breaches);
  if (parsed.mode === "email") text += results.length
    ? "\n\n🌍 ذكر عام مفهرس للبريد:\n" + results.map((r, i) =>
        `${i + 1}. ${r.title}${r.snippet ? "\n   " + r.snippet : ""}`).join("\n")
    : "\n\n🌍 لا ذكر عام مفهرس ظهر للبريد في البحث العام.";
  return { text: text.slice(0, 3900), buttons: breachButtons(),
    resultButtons: linkButtons(results.map((r, i) => [`🌍 نتيجة ${i + 1}`, r.url])) };
}
// ---------- Godorker: safe public-index dorks, data/snippets only ----------
// Public mentions/pages only. No leak/password/private-file dorks, and the
// report carries no raw links or buttons — titles + snippets as data.
export function parseDorkInput(text) {
  const m = String(text || "").trim().match(/^\/dork\s+@?([A-Za-z0-9_.-]{3,64})$/i);
  if (!m) return null;
  const target = m[1].toLowerCase();
  if (parseDomain(target)) return { kind: "domain", target };
  if (/^[a-z0-9_.-]{3,32}$/.test(target)) return { kind: "username", target };
  return null;
}
export function safeDorkQueries({ kind, target }) {
  if (kind === "domain") return [
    `site:${target}`,
    `site:${target} inurl:about OR inurl:contact OR inurl:team`,
    `"${target}" -site:${target}`,
  ];
  return [
    `"@${target}"`,
    `"${target}" site:t.me`,
    `inurl:${target} "${target}"`,
  ];
}
export function buildDorkReport(input, results) {
  const L = [`🔎 بحث عام (Godorker): ${input.kind === "domain" ? input.target : "@" + input.target}`];
  if (!results?.length) {
    L.push("لا نتائج عامة مفهرسة ظهرت.");
    return L.join("\n");
  }
  for (const [i, r] of results.slice(0, 8).entries()) {
    L.push(`${i + 1}. ${r.title}`);
    if (r.snippet) L.push(`   ${r.snippet.slice(0, 200)}`);
  }
  return L.join("\n").slice(0, 3900);
}
export async function lookupDork(env, input, fetchImpl = fetch) {
  const batches = await Promise.all(safeDorkQueries(input).map(q =>
    searchPublicWeb(env, q, fetchImpl).catch(() => [])));
  const seen = new Set(), results = [];
  const needle = input.target.replace(/^www\./, "");
  for (const r of batches.flat()) {
    const hay = `${r.title || ""} ${r.snippet || ""} ${r.url || ""}`.toLowerCase();
    if (!hay.includes(needle) || seen.has(r.url)) continue;
    seen.add(r.url); results.push(r);
  }
  return { text: buildDorkReport(input, results) }; // data only: no buttons
}
// ---------- Telegram public t.me page (works for users getChat cannot see) ----------
function decodeEntities(t) {
  return String(t || "").replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&")
    .replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
}
export function parseTmePage(html, username) {
  const h = String(html || "");
  const meta = n => { const m = h.match(new RegExp(
    `<meta property="og:${n}" content="([^"]*)"`)); return m ? decodeEntities(m[1]) : ""; };
  const extraM = h.match(/tgme_page_extra">([^<]*)</);
  let extra = extraM ? decodeEntities(extraM[1]) : "";
  if (extra.startsWith("@")) extra = "";
  const name = meta("title");
  let bio = meta("description");
  if (/^You can (view and join|contact)/i.test(bio)) bio = "";
  const image = meta("image");
  const isChannel = /subscribers/i.test(extra) || h.includes("Preview channel");
  const isGroup = /members/i.test(extra);
  const exists = !!name && !/^(Telegram|Launch @)/i.test(name) || isChannel || isGroup;
  if (!exists) return null;
  return { username, name, bio, extra,
    photo: image.startsWith("https://") ? image : "",
    kind: isChannel ? "قناة" : isGroup ? "جروب" : "حساب/بوت",
    preview: h.includes(`/s/${username}`) ? `https://t.me/s/${username}` : "" };
}
export async function fetchTmePage(env, username, fetchImpl = fetch) {
  const key = "tme:" + username.toLowerCase();
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 21600000) return cached.page;
  const r = await fetchImpl(`https://t.me/${username}`, {
    headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot)" },
    signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (!r || !r.ok) return null;
  const page = parseTmePage(await r.text().catch(() => ""), username);
  if (page) await kvPut(env, key, { ts: Date.now(), page }).catch(() => null);
  return page;
}
export function parseTmePreview(html, limit = 3) {
  const posts = [];
  const blocks = String(html || "").split("tgme_widget_message_wrap").slice(1);
  for (const b of blocks) {
    const t = b.match(/tgme_widget_message_text[^>]*>([\s\S]*?)<\/div>/);
    if (!t) continue;
    const views = b.match(/tgme_widget_message_views">([^<]+)</);
    const date = b.match(/<time datetime="([^"]+)"/);
    posts.push({ text: stripTags(t[1]).slice(0, 240),
      views: views ? stripTags(views[1]) : "",
      date: date ? date[1].slice(0, 10) : "" });
  }
  return posts.slice(-limit).reverse();
}
export async function fetchTmePreview(env, username, fetchImpl = fetch) {
  const key = "tmepreview:" + username.toLowerCase();
  const cached = await kvGet(env, key).catch(() => null);
  if (cached && Date.now() - cached.ts < 3600000) return cached.posts;
  const r = await fetchImpl(`https://t.me/s/${username}`, {
    headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot)" },
    signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (!r?.ok) return [];
  const posts = parseTmePreview(await r.text().catch(() => ""));
  if (posts.length) await kvPut(env, key, { ts: Date.now(), posts }).catch(() => null);
  return posts;
}
export function buildReport({ snap, history, photos, index, memberCount, admins, page, posts, publicIndex }) {
  const L = [`🔍 @${snap.username || page?.username || "—"}`];
  const name = snap.name || page?.name || "";
  const bio = snap.bio || page?.bio || "";
  if (name) L.push(`• الاسم: ${name}`);
  if (bio) L.push(`• النبذة: ${bio.slice(0, 300)}`);
  const kind = page?.kind || snap.type || "";
  const meta = [kind, memberCount ? `${memberCount} عضو/مشترك` : "",
    snap.id ? `ID: ${snap.id}` : ""].filter(Boolean).join(" | ");
  if (meta) L.push(`• ${meta}`);
  if (snap.usernames?.length > 1)
    L.push(`• يوزرات: ${snap.usernames.map(u => "@" + u).join(" ")}`);
  if (photos) L.push(`• صور البروفايل الظاهرة: ${photos}`);
  if (admins?.length)
    L.push(`• أدمن: ${admins.map(a => "@" + (a.username || a.first_name)).join(" ")}`);
  const contacts = extractPublicContacts([snap.bio, page?.bio].filter(Boolean).join(" "));
  for (const ph of contacts.phones) {
    const n = normalizePhone(ph);
    if (n) L.push(buildPhoneReport(n, "منشور في النبذة"));
  }
  if (contacts.locations.length) L.push(`• موقع مذكور: ${contacts.locations.join("، ")}`);
  if (history?.length && !/^أول رصد/.test(history[0]))
    L.push(`• تغيّرات مرصودة: ${history.join("؛ ")}`);
  if (posts?.length) L.push(`• 📰 أحدث المنشورات:\n${posts.map(p =>
    `  ${p.date ? "[" + p.date + "] " : ""}${p.text}${p.views ? " 👁 " + p.views : ""}`).join("\n")}`);
  if (index) {
    const a = activityStats(index.messages || []);
    const adminChats = (index.chats || []).filter(c => /admin|creator/i.test(c.role || "")).length;
    L.push("", "📊 إحصائيات مرصودة:");
    L.push(`• تنوع الرسائل: ${a.diversityPct}%`);
    if (a.firstDate) L.push(`• من ${a.firstDate} إلى ${a.lastDate}`);
    L.push(`• ${a.total} رسالة في ${a.chatCount} شات`);
    L.push(`• ردود: ${a.replyPct}% | منشنات: ${a.mentions} | ملصقات: ${a.stickers}`);
    if (a.topChats.length) L.push(`• أكثر شات: ${a.topChats[0][0]} (${a.topChats[0][1]})`);
    if (adminChats) L.push(`• أدمن في شاتات: ${adminChats}`);
    if (index.stickerSets?.length)
      L.push(`• مجموعات ملصقات: ${index.stickerSets.length} (${index.stickerSets.join("، ")})`);
    if (a.topChats.length)
      L.push(`• الجروبات: ${a.topChats.map(([c, n]) => `${c} (${n})`).join("، ")}`);
    for (const p of index.publicPhones || []) {
      const n = normalizePhone(p.phone);
      if (n) L.push(buildPhoneReport(n, `نشره بنفسه في ${p.source}`));
    }
    const recent = (index.messages || []).slice(0, 5);
    if (recent.length) L.push(`• أحدث رسائل مرصودة:\n${recent.map(m =>
      `  [${m.chat_title}] ${(m.text || "").slice(0, 120)}`).join("\n")}`);
  }
  if (publicIndex?.length) L.push(`• 🌍 ذكر عام:\n${publicIndex.map(h =>
    `  ${h.isProfile ? "👤" : "📢"} ${h.title || "@" + h.username} (@${h.username})${h.members ? " — " + h.members : ""}${h.snippet && !h.isProfile ? "\n     " + h.snippet : ""}`).join("\n")}`);
  return L.join("\n").slice(0, 4000);
}

// ---------- Instagram public OSINT (HikerAPI optional, free-quota hard stop) ----------
// OSINTgram (Datalux, GPL-3.0) ideas only; no code copied. HikerAPI is a
// third-party paid-per-request API: we use ONLY its free 100 requests, then
// auto-disable forever (KV flag) and fall back to free public links. Never pay.
export const HIKER_FREE_LIMIT = 100;
export function parseIgUsername(text) {
  if (!text) return null;
  const t = String(text).trim();
  const m = t.match(/^(?:\/ig\s+|ig:\s*|instagram:\s*)@?([A-Za-z0-9._]{1,30})$/i)
    || t.match(/^(?:https?:\/\/)?(?:www\.)?instagram\.com\/([A-Za-z0-9._]{1,30})\/?(?:\?.*)?$/i);
  if (!m) return null;
  const u = m[1].replace(/^\.+|\.+$/g, "");
  if (!u || /^(p|reel|reels|stories|explore|accounts)$/i.test(u)) return null;
  return u.toLowerCase();
}
export function igFallbackLinks(username) {
  const q = encodeURIComponent(username);
  return [
    ["Instagram", `https://www.instagram.com/${username}/`],
    ["Dumpor (مرآة عامة)", `https://dumpor.io/v/${username}`],
    ["Imginn (مرآة عامة)", `https://imginn.com/${username}/`],
    ["بحث Google", `https://www.google.com/search?q=${encodeURIComponent('site:instagram.com "' + username + '"')}`],
    ["بحث Bing", `https://www.bing.com/search?q=${q}+instagram`],
    ["Picuki (مرآة)", `https://www.picuki.com/profile/${username}`],
    ["Pixwox (مرآة)", `https://www.pixwox.com/profile/${username}/`],
    ["Yandex صور", `https://yandex.com/images/search?text=${q}+instagram`],
  ];
}
export function normalizeIgProfile(data) {
  const u = data?.user || data?.response?.user || data?.response || data || {};
  return {
    id: u.pk ?? u.id ?? null, username: u.username || "", fullName: u.full_name || "",
    bio: u.biography || "", externalUrl: u.external_url || "",
    followers: u.follower_count ?? null, following: u.following_count ?? null,
    posts: u.media_count ?? null, isPrivate: !!u.is_private, isVerified: !!u.is_verified,
    isBusiness: !!(u.is_business || u.is_professional_account),
    category: u.category_name || u.category || "",
    // Public contact/location ONLY as exposed on the public profile by the API.
    publicEmail: u.public_email || "", publicPhone: u.public_phone_number || "",
    address: [u.address_street, u.city_name].filter(Boolean).join("، "),
    profilePic: u.profile_pic_url_hd || u.profile_pic_url || "",
  };
}
export function normalizeIgPosts(data) {
  const items = data?.response?.items || data?.items || data?.response || [];
  return (Array.isArray(items) ? items : []).slice(0, 9).map(m => ({
    code: m.code || "", caption: (m.caption?.text || m.caption_text || "").slice(0, 160),
    likes: m.like_count ?? null, comments: m.comment_count ?? null,
    plays: m.play_count ?? m.ig_play_count ?? null,
    location: m.location?.name || "",
    ts: m.taken_at || null,
  }));
}
export function buildIgReport({ profile, posts, quota, notice }) {
  const L = [`📸 تقرير إنستجرام عام: @${profile.username}`];
  if (profile.fullName) L.push(`• الاسم: ${profile.fullName}${profile.isVerified ? " ✓ موثّق" : ""}`);
  L.push(`• النوع: ${profile.isPrivate ? "خاص" : "عام"}${profile.isBusiness ? " / بيزنس" : ""}${profile.category ? " — " + profile.category : ""} | ID: ${profile.id ?? "—"}`);
  if (profile.followers != null) L.push(`• المتابِعون: ${profile.followers} | بيتابع: ${profile.following ?? "—"} | المنشورات: ${profile.posts ?? "—"}`);
  if (profile.bio) L.push(`• النبذة: ${profile.bio.slice(0, 300)}`);
  if (profile.externalUrl) { try {
    L.push(`• رابط خارجي: ${new URL(profile.externalUrl).hostname} (زر تحت)`);
  } catch {} }
  const links = extractLinks(profile.bio);
  if (links.length) L.push(`• روابط في النبذة: ${links.map(l => {
    try { return new URL(l).hostname; } catch { return "رابط"; } }).join("، ")}`);
  if (profile.publicEmail) L.push(`• بريد معروض علنًا في البروفايل: ${profile.publicEmail}`);
  if (profile.publicPhone) {
    const n = normalizePhone(profile.publicPhone);
    L.push(n ? buildPhoneReport(n, "معروض علنًا في بروفايل إنستجرام")
      : `• رقم معروض علنًا في البروفايل: ${profile.publicPhone}`);
  }
  if (profile.address) L.push(`• عنوان بيزنس معروض علنًا: ${profile.address}`);
  const contacts = extractPublicContacts(profile.bio);
  for (const ph of contacts.phones) {
    const n = normalizePhone(ph);
    if (n) L.push(buildPhoneReport(n, "منشور في نبذة إنستجرام بنفسه"));
  }
  if (contacts.locations.length) L.push(`• موقع مذكور في النبذة: ${contacts.locations.join("، ")}`);
  if (posts?.length) L.push(`• أحدث منشورات عامة:\n${posts.slice(0, 5).map(p =>
    `  منشور — ❤️${p.likes ?? "—"} 💬${p.comments ?? "—"}${p.location ? " 📍" + p.location : ""}${p.caption ? " | " + p.caption.slice(0, 80) : ""}`).join("\n")}`);
  if (quota) L.push(`• طلبات HikerAPI المجانية المستهلكة: ${quota.used}/${quota.limit} (المتبقي ${Math.max(0, quota.limit - quota.used)})`);
  if (notice) L.push(notice);
  return L.join("\n").slice(0, 4000);
}
export function igFallbackReport(username, notice, mirror) {
  const L = [`📸 إنستجرام: @${username}`, notice];
  if (mirror?.title) L.push(`• من المرآة العامة: ${mirror.title}`);
  if (mirror?.description) L.push(`• ${mirror.description}`);
  return L.join("\n");
}
export function igButtons(username) { return linkButtons(igFallbackLinks(username)); }
export async function fetchIgMirror(env, username, fetchImpl = fetch) {
  const r = await fetchImpl(`https://dumpor.io/v/${username}`, {
    headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot)" },
    signal: AbortSignal.timeout(8000) }).catch(() => null);
  if (!r?.ok) return null;
  const h = await r.text().catch(() => "");
  const og = n => { const m = h.match(new RegExp(
    `<meta property="og:${n}" content="([^"]*)"`)); return m ? stripTags(m[1]) : ""; };
  const title = og("title"), description = og("description");
  return (title || description) ? { title, description } : null;
}
// Reserve quota BEFORE each billed call (failures may bill too). Hard stop.
export async function reserveHikerQuota(env, n = 1) {
  const limit = Math.min(HIKER_FREE_LIMIT, Number(env.HIKER_FREE_LIMIT) || HIKER_FREE_LIMIT);
  const state = (await kvGet(env, "hiker:quota")) || { used: 0, disabled: false };
  if (state.disabled || state.used + n > limit) {
    if (!state.disabled) await kvPut(env, "hiker:quota", { used: state.used, disabled: true });
    return { ok: false, used: state.used, limit };
  }
  const used = state.used + n;
  await kvPut(env, "hiker:quota", { used, disabled: used >= limit });
  return { ok: true, used, limit };
}
async function hikerGet(env, path, params) {
  const u = new URL("https://api.hikerapi.com" + path);
  for (const [k, v] of Object.entries(params)) u.searchParams.set(k, v);
  const r = await fetch(u, { headers: { "x-access-key": env.HIKERAPI_KEY },
    signal: AbortSignal.timeout(10000) }).catch(() => null);
  if (!r) return { status: 0, data: null };
  const data = await r.json().catch(() => null);
  return { status: r.status, data };
}
async function lookupIg(env, username) {
  const cached = await kvGet(env, "igcache:" + username);
  if (cached && Date.now() - cached.ts < 86400000)
    return { text: cached.report + "\n♻️ من الكاش — صفر طلبات.",
      photo: cached.photo || "", buttons: igButtons(username) };
  if (!env.HIKERAPI_KEY) {
    const mirror = await fetchIgMirror(env, username).catch(() => null);
    return { text: igFallbackReport(username,
      "⚠️ بيانات إنستجرام الحقيقية (متابِعون/منشورات/نبذة) محتاجة تفعيل مفتاح HikerAPI المجاني: سجّل في hikerapi.com، أكّد حساب تيليجرام، واعمل مفتاح (100 طلب مجانًا بلا بطاقة) وحطه كسر HIKERAPI_KEY — بعدها التقرير بيبقى كامل. لحد ما يتفعّل، دي المرآة العامة.",
      mirror), buttons: igButtons(username) };
  }
  // Profile (1 request) + posts (1 request) = 2 per fresh public lookup.
  let q = await reserveHikerQuota(env, 1);
  if (!q.ok) return { text: igFallbackReport(username, `⛔ خلصت الطلبات المجانية (${q.used}/${q.limit}) — اتقفل HikerAPI نهائيًا ومش هندفع.`), buttons: igButtons(username) };
  const prof = await hikerGet(env, "/v2/user/by/username", { username });
  if (prof.status !== 200 || !prof.data)
    return { text: igFallbackReport(username, `⚠️ HikerAPI رد ${prof.status} (اتحسب طلب). المتبقي ${q.limit - q.used}.`), buttons: igButtons(username) };
  const profile = normalizeIgProfile(prof.data);
  if (!profile.username) profile.username = username;
  let posts = null, notice = "";
  if (profile.isPrivate) notice = "🔒 حساب خاص — البروفايل الأساسي فقط، ومستهلكناش طلب منشورات.";
  else if (profile.id != null) {
    q = await reserveHikerQuota(env, 1);
    if (q.ok) {
      const med = await hikerGet(env, "/g2/user/medias", { user_id: String(profile.id), flat: "true" });
      if (med.status === 200) posts = normalizeIgPosts(med.data);
      else notice = `⚠️ المنشورات: HikerAPI رد ${med.status}.`;
    } else notice = "⛔ خلصت الطلبات المجانية قبل المنشورات — البروفايل بس، ومش هندفع.";
  }
  const report = buildIgReport({ profile, posts, quota: q, notice });
  await kvPut(env, "igcache:" + username,
    { ts: Date.now(), report, photo: profile.profilePic || "" });
  return { text: report, photo: profile.profilePic || "",
    buttons: igButtons(username) };
}


// ---------- cross-platform username OSINT (Maigret/Sherlock/WhatsMyName idea) ----------
// soxoj/maigret (MIT, 42k★) checks 6K sites; we implement a curated fast subset
// ourselves (no copied data/code): public profile URL status only.
// 200 = likely exists, 404 = likely absent, anything else = unknown (never
// claimed as proof). Results cached 24h in KV.
export const CROSS_SITES = [
  ["GitHub","https://github.com/{}"],["GitLab","https://gitlab.com/{}"],
  ["Instagram","https://www.instagram.com/{}/"],["TikTok","https://www.tiktok.com/@{}"],
  ["X","https://x.com/{}"],["YouTube","https://www.youtube.com/@{}"],
  ["Reddit","https://www.reddit.com/user/{}"],["Twitch","https://www.twitch.tv/{}"],
  ["Pinterest","https://www.pinterest.com/{}/"],["Snapchat","https://www.snapchat.com/add/{}"],
  ["Threads","https://www.threads.net/@{}"],["Facebook","https://www.facebook.com/{}"],
  ["VK","https://vk.com/{}"],["Steam","https://steamcommunity.com/id/{}"],
  ["Medium","https://medium.com/@{}"],["Dev.to","https://dev.to/{}"],
  ["Keybase","https://keybase.io/{}"],["Gravatar","https://gravatar.com/{}"],
  ["About.me","https://about.me/{}"],["Linktree","https://linktr.ee/{}"],
  ["Behance","https://www.behance.net/{}"],["Dribbble","https://dribbble.com/{}"],
  ["SoundCloud","https://soundcloud.com/{}"],["Spotify","https://open.spotify.com/user/{}"],
  ["Vimeo","https://vimeo.com/{}"],["Flickr","https://www.flickr.com/people/{}"],
  ["Tumblr","https://{}.tumblr.com"],["Blogger","https://{}.blogspot.com"],
  ["WordPress","https://{}.wordpress.com"],["Patreon","https://www.patreon.com/{}"],
  ["Ko-fi","https://ko-fi.com/{}"],["Chess.com","https://www.chess.com/member/{}"],
  ["Duolingo","https://www.duolingo.com/profile/{}"],["Codeforces","https://codeforces.com/profile/{}"],
  ["LeetCode","https://leetcode.com/u/{}/"],["HackerNews","https://news.ycombinator.com/user?id={}"],
  // EagleOsint-inspired expansion; each added site was live-probed
  // 2026-12-23: known profile 200, nonexistent profile 404.
  ["Codeberg","https://codeberg.org/{}"],["DockerHub","https://hub.docker.com/u/{}"],
  ["AtCoder","https://atcoder.jp/users/{}"],["MyAnimeList","https://myanimelist.net/profile/{}"],
  ["Substack","https://{}.substack.com"],["Neocities","https://{}.neocities.org"],
  ["SourceForge","https://sourceforge.net/u/{}/profile/"],["Launchpad","https://launchpad.net/~{}"],
  ["OpenStreetMap","https://www.openstreetmap.org/user/{}"],
  ["Wikipedia","https://en.wikipedia.org/wiki/User:{}"],
  ["Scribd","https://www.scribd.com/{}"],["Wattpad","https://www.wattpad.com/user/{}"],
  ["itch.io","https://{}.itch.io"],["GitBook","https://{}.gitbook.io"],
  ["Hashnode","https://{}.hashnode.dev"],["HuggingFace","https://huggingface.co/{}"],
  ["RubyGems","https://rubygems.org/profiles/{}"],["NuGet","https://www.nuget.org/profiles/{}"],
  ["Packagist","https://packagist.org/users/{}/"],["Exercism","https://exercism.org/profiles/{}"],
  ["Codewars","https://www.codewars.com/users/{}"],["LightOJ","https://lightoj.com/user/{}"],
  ["HackerEarth","https://www.hackerearth.com/@{}"],["Gitea","https://gitea.com/{}"],
  ["SourceHut","https://sr.ht/~{}/"],["Fosstodon","https://fosstodon.org/@{}"],
  ["Mastodon.social","https://mastodon.social/@{}"],["Farcaster","https://warpcast.com/{}"],
  ["Lens","https://hey.xyz/u/{}"],["OpenSea","https://opensea.io/{}"],
  ["Zora","https://zora.co/@{}"],["Cargo","https://{}.cargo.site"],
  ["Roblox","https://www.roblox.com/users/profile?username={}"],
  ["Miraheze","https://meta.miraheze.org/wiki/User:{}"],
  ["Wikimedia","https://meta.wikimedia.org/wiki/User:{}"],
  ["OpenLibrary","https://openlibrary.org/people/{}"],
  ["MusicBrainz","https://musicbrainz.org/user/{}"],
];
export function classifyCrossStatus(status) {
  if (status === 200) return "likely";
  if (status === 404 || status === 410) return "absent";
  return "unknown";
}
export function usernameVariants(u) {
  const base = String(u).toLowerCase().replace(/[^a-z0-9_.-]/g, "");
  const v = new Set([base, base.replace(/_/g, ""), base.replace(/_/g, "."),
    base.replace(/\./g, "_"), base + "_", "_" + base]);
  return [...v].filter(x => x.length >= 3).slice(0, 6);
}
export const CROSS_CHECK_BUDGET = 40; // stay under CF free 50 subrequests/invocation
export async function checkCrossPlatform(env, username, fetchImpl = fetch) {
  const key = "cross:" + username.toLowerCase();
  const cached = await kvGet(env, key);
  const byName = {};
  if (cached?.results) for (const r of cached.results) byName[r.name] = r;
  const fresh = cached && Date.now() - cached.ts < 86400000;
  const todo = fresh ? CROSS_SITES.filter(([name]) => !byName[name]) : CROSS_SITES;
  const batch = todo.slice(0, CROSS_CHECK_BUDGET);
  const checked = await Promise.all(batch.map(async ([name, tpl]) => {
    const url = tpl.replace("{}", encodeURIComponent(username));
    try {
      const r = await fetchImpl(url, { redirect: "manual",
        headers: { "user-agent": "Mozilla/5.0 (compatible; LightEyeBot public-profile-check)" },
        signal: AbortSignal.timeout(4000) });
      return { name, url, state: classifyCrossStatus(r.status) };
    } catch { return { name, url, state: "unknown" }; }
  }));
  for (const r of checked) byName[r.name] = r;
  const results = CROSS_SITES.map(([name]) => byName[name]).filter(Boolean);
  const out = { ts: fresh ? cached.ts : Date.now(), username, results,
    totalSites: CROSS_SITES.length,
    remaining: CROSS_SITES.length - results.length,
    likely: results.filter(r => r.state === "likely"),
    absent: results.filter(r => r.state === "absent").length,
    unknown: results.filter(r => r.state === "unknown").length };
  await kvPut(env, key, out);
  return { ...out, cached: batch.length === 0 };
}
// Confirmed-profile metadata from public APIs (verified live 2026-12-24:
// GitLab/Dev.to/Chess/Codeforces/HN/Keybase/Gravatar ok; Reddit 403).
export async function enrichCross(env, username, likely, fetchImpl = fetch) {
  const jobs = {
    GitHub: async () => { const r = await fetchImpl(
      "https://api.github.com/users/" + encodeURIComponent(username),
      { headers: { accept: "application/vnd.github+json", "user-agent": "LightEyeBot" },
        signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = await r.json(); return [u.name, u.bio,
        u.followers != null ? `متابِعون ${u.followers}` : "",
        u.public_repos != null ? `repos ${u.public_repos}` : "",
        u.location || ""].filter(Boolean).join(" — ").slice(0, 200); },
    GitLab: async () => { const r = await fetchImpl(
      "https://gitlab.com/api/v4/users?username=" + encodeURIComponent(username),
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = (await r.json())?.[0]; return u ? [u.name, u.state].filter(Boolean).join(" — ") : ""; },
    "Dev.to": async () => { const r = await fetchImpl(
      "https://dev.to/api/users/by_username?url=" + encodeURIComponent(username),
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = await r.json(); return [u.name, u.summary,
        u.github_username ? "GitHub @" + u.github_username : ""]
        .filter(Boolean).join(" — ").slice(0, 200); },
    "Chess.com": async () => { const r = await fetchImpl(
      "https://api.chess.com/pub/player/" + encodeURIComponent(username.toLowerCase()),
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = await r.json(); return [u.name, u.country?.split("/").pop(),
        u.followers != null ? `متابِعون ${u.followers}` : ""].filter(Boolean).join(" — "); },
    Codeforces: async () => { const r = await fetchImpl(
      "https://codeforces.com/api/user.info?handles=" + encodeURIComponent(username),
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = (await r.json())?.result?.[0];
      return u ? [[u.firstName, u.lastName].filter(Boolean).join(" "),
        u.country, u.rating != null ? `rating ${u.rating} (${u.rank || ""})` : ""]
        .filter(Boolean).join(" — ") : ""; },
    HackerNews: async () => { const r = await fetchImpl(
      "https://hacker-news.firebaseio.com/v0/user/" + encodeURIComponent(username) + ".json",
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = await r.json(); return u ? `karma ${u.karma ?? "—"} — ${stripTags(u.about || "").slice(0, 120)}` : ""; },
    Keybase: async () => { const r = await fetchImpl(
      "https://keybase.io/_/api/1.0/user/lookup.json?username=" + encodeURIComponent(username),
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = (await r.json())?.them; if (!u) return "";
      const proofs = Object.keys(u.proofs_summary?.by_presentation_group || {});
      return [u.profile?.full_name, u.profile?.bio,
        proofs.length ? "حسابات موثقة: " + proofs.join("، ") : ""]
        .filter(Boolean).join(" — ").slice(0, 220); },
    Gravatar: async () => { const r = await fetchImpl(
      "https://gravatar.com/" + encodeURIComponent(username.toLowerCase()) + ".json",
      { signal: AbortSignal.timeout(6000) }); if (!r.ok) return "";
      const u = (await r.json())?.entry?.[0];
      return u ? [u.displayName, u.aboutMe, u.currentLocation]
        .filter(Boolean).join(" — ").slice(0, 200) : ""; },
  };
  const targets = likely.filter(r => jobs[r.name]).slice(0, 8);
  await Promise.all(targets.map(async r => {
    r.meta = await jobs[r.name]().catch(() => ""); }));
  return likely;
}
export function crossButtons(cross) {
  return linkButtons(cross.likely.slice(0, 12).map(r => [r.name, r.url]));
}
export function buildCrossReport(cross) {
  const L = [`🌐 نفس اليوزر عبر المنصات: @${cross.username}`,
    `اتفحص ${cross.results.length}/${cross.totalSites || cross.results.length} موقعًا عامًا — محتمل الوجود ${cross.likely.length}، غير موجود غالبًا ${cross.absent}، غير مؤكد ${cross.unknown}.`];
  if (cross.remaining) L.push(`⏳ باقي ${cross.remaining} موقعًا — ابعت /cross ${cross.username} تاني عشان يكمل الباقي.`);
  if (cross.likely.length) L.push(`• بروفايلات بنفس اليوزر:\n${cross.likely.map(r =>
    `  ✅ ${r.name}${r.meta ? " — " + r.meta : ""}`).join("\n")}`);
  else L.push("• لا بروفايلات مؤكدة بنفس اليوزر في اللي اتفحص.");
  L.push(`• صيغ بديلة تستحق التجربة: ${usernameVariants(cross.username).join("، ")}`);
  if (cross.cached) L.push("♻️ من الكاش (24 ساعة).");
  return L.join("\n").slice(0, 4000);
}


// ---------- EagleOsint-inspired safe features (public/free only) ----------
// Rejected by design: facedumper, mailfinder, breach/leak lookup, phone
// extraction, private-data scraping. Only public APIs, public DNS/RDAP,
// and search-link generation below.
export function parseDomain(text) {
  if (!text) return null;
  let d = String(text).trim().toLowerCase()
    .replace(/^\/(?:domain|dns|whois|rdap)\s+/i, "")
    .replace(/^https?:\/\//, "").split(/[/?#]/)[0]
    .replace(/:\d+$/, "").replace(/\.$/, "");
  if (!/^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(d))
    return null;
  if (d === "localhost" || d.endsWith(".local") || d.endsWith(".internal"))
    return null;
  return d;
}
export function domainLinks(domain) {
  const q = encodeURIComponent(domain);
  return [
    ["WHOIS", `https://who.is/whois/${q}`],
    ["RDAP", `https://rdap.org/domain/${q}`],
    ["DNS", `https://dnschecker.org/all-dns-records-of-domain.php?query=${q}`],
    ["crt.sh شهادات", `https://crt.sh/?q=${q}`],
    ["Wayback", `https://web.archive.org/web/*/${q}`],
    ["Google", `https://www.google.com/search?q=${encodeURIComponent('site:' + domain)}`],
  ];
}
export function normalizeRdap(data) {
  if (!data || typeof data !== "object") return null;
  const events = {};
  for (const e of data.events || []) events[e.eventAction] = e.eventDate;
  let registrar = "";
  for (const ent of data.entities || [])
    if ((ent.roles || []).includes("registrar"))
      registrar = ent.vcardArray?.[1]?.find(v => v[0] === "fn")?.[3] || registrar;
  return {
    domain: data.ldhName || "", status: data.status || [],
    registrar, created: events.registration || "",
    updated: events["last changed"] || "", expires: events.expiration || "",
    nameservers: (data.nameservers || []).map(n => n.ldhName).filter(Boolean),
    dnssec: !!data.secureDNS?.delegationSigned,
  };
}
export function buildDomainReport(domain, rdap, dns) {
  const L = [`🌍 تقرير دومين عام: ${domain}`];
  if (rdap) {
    if (rdap.registrar) L.push(`• المسجّل: ${rdap.registrar}`);
    if (rdap.created) L.push(`• الإنشاء: ${rdap.created.slice(0, 10)} | الانتهاء: ${(rdap.expires || "—").slice(0, 10)} | آخر تحديث: ${(rdap.updated || "—").slice(0, 10)}`);
    if (rdap.status.length) L.push(`• الحالة: ${rdap.status.join("، ")}`);
    L.push(`• DNSSEC: ${rdap.dnssec ? "مفعّل" : "غير مفعّل/غير ظاهر"}`);
    if (rdap.nameservers.length) L.push(`• Nameservers: ${rdap.nameservers.join("، ")}`);
  } else L.push("• RDAP: لا رد متاح — جرّب روابط WHOIS تحت.");
  for (const [type, vals] of Object.entries(dns || {}))
    if (vals?.length) L.push(`• DNS ${type}: ${vals.slice(0, 6).join(" | ")}`);
  return L.join("\n").slice(0, 4000);
}
export async function lookupDomain(env, domain, fetchImpl = fetch) {
  const key = "domain:" + domain;
  const cached = await kvGet(env, key);
  if (cached && Date.now() - cached.ts < 86400000)
    return cached.report + "\n♻️ من الكاش (24 ساعة).";
  const types = ["A", "AAAA", "MX", "NS", "TXT", "CNAME"];
  const [rdapRes, ...dnsRes] = await Promise.all([
    fetchImpl("https://rdap.org/domain/" + encodeURIComponent(domain),
      { headers: { accept: "application/rdap+json" },
        signal: AbortSignal.timeout(8000) }).catch(() => null),
    ...types.map(t => fetchImpl(
      `https://cloudflare-dns.com/dns-query?name=${encodeURIComponent(domain)}&type=${t}`,
      { headers: { accept: "application/dns-json" },
        signal: AbortSignal.timeout(6000) }).catch(() => null)),
  ]);
  const rdap = rdapRes?.ok ? normalizeRdap(await rdapRes.json().catch(() => null)) : null;
  const dns = {};
  for (let i = 0; i < types.length; i++) {
    const data = dnsRes[i]?.ok ? await dnsRes[i].json().catch(() => null) : null;
    dns[types[i]] = (data?.Answer || []).map(a => String(a.data).slice(0, 180));
  }
  const report = buildDomainReport(domain, rdap, dns);
  await kvPut(env, key, { ts: Date.now(), report });
  return report;
}
export function parseGithubUsername(text) {
  const m = String(text || "").trim()
    .match(/^\/(?:github|gh)\s+@?([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)$/i);
  return m ? m[1] : null;
}
export function normalizeGithubProfile(u) {
  if (!u || typeof u !== "object") return null;
  return {
    login: u.login || "", name: u.name || "", type: u.type || "",
    bio: u.bio || "", company: u.company || "", location: u.location || "",
    blog: u.blog || "", twitter: u.twitter_username || "",
    followers: u.followers ?? null, following: u.following ?? null,
    repos: u.public_repos ?? null, gists: u.public_gists ?? null,
    created: u.created_at || "", url: u.html_url || "",
    // Deliberately no email field: mailfinder/extraction is rejected.
  };
}
export function buildGithubReport(profile, repos, orgs) {
  const L = [`🐙 تقرير GitHub عام: @${profile.login}`];
  if (profile.name) L.push(`• الاسم: ${profile.name} | النوع: ${profile.type}`);
  if (profile.bio) L.push(`• النبذة: ${profile.bio.slice(0, 300)}`);
  if (profile.company || profile.location)
    L.push(`• جهة/مكان معلن: ${[profile.company, profile.location].filter(Boolean).join(" — ")}`);
  if (profile.blog) { try {
    L.push(`• موقع معلن: ${new URL(profile.blog.startsWith("http") ? profile.blog : "https://" + profile.blog).hostname}`);
  } catch { L.push(`• موقع معلن: ${profile.blog.slice(0, 60)}`); } }
  if (profile.twitter) L.push(`• X معلن: @${profile.twitter}`);
  L.push(`• متابِعون: ${profile.followers ?? "—"} | بيتابع: ${profile.following ?? "—"} | Repos عامة: ${profile.repos ?? "—"} | Gists: ${profile.gists ?? "—"}`);
  if (profile.created) L.push(`• إنشاء الحساب: ${profile.created.slice(0, 10)}`);
  if (orgs?.length) L.push(`• منظمات عامة: ${orgs.map(o => "@" + o).join(" ")}`);
  if (repos?.length) L.push(`• أحدث Repos عامة:\n${repos.slice(0, 5).map(r =>
    `  ${r.name} ⭐${r.stars ?? 0}${r.language ? " " + r.language : ""}`).join("\n")}`);
  return L.join("\n").slice(0, 4000);
}
export async function lookupGithub(env, username, fetchImpl = fetch) {
  const key = "github:" + username.toLowerCase();
  const cached = await kvGet(env, key);
  if (cached && Date.now() - cached.ts < 86400000)
    return cached.report + "\n♻️ من الكاش (24 ساعة).";
  const headers = { accept: "application/vnd.github+json",
    "user-agent": "LightEyeBot public-profile-check" };
  const base = "https://api.github.com/users/" + encodeURIComponent(username);
  const [profRes, repoRes, orgRes] = await Promise.all([
    fetchImpl(base, { headers, signal: AbortSignal.timeout(8000) }).catch(() => null),
    fetchImpl(base + "/repos?sort=updated&per_page=5",
      { headers, signal: AbortSignal.timeout(8000) }).catch(() => null),
    fetchImpl(base + "/orgs?per_page=10",
      { headers, signal: AbortSignal.timeout(8000) }).catch(() => null),
  ]);
  if (!profRes?.ok)
    return `🐙 GitHub: مش لاقي @${username} عامًا أو الـAPI العام رد ${profRes?.status ?? "بلا رد"}.`;
  const profile = normalizeGithubProfile(await profRes.json().catch(() => null));
  const repoData = repoRes?.ok ? await repoRes.json().catch(() => []) : [];
  const orgData = orgRes?.ok ? await orgRes.json().catch(() => []) : [];
  const repos = (Array.isArray(repoData) ? repoData : []).map(r => ({
    name: r.name, stars: r.stargazers_count, language: r.language,
    url: r.html_url }));
  const orgs = (Array.isArray(orgData) ? orgData : []).map(o => o.login).filter(Boolean);
  const report = buildGithubReport(profile, repos, orgs);
  await kvPut(env, key, { ts: Date.now(), report });
  return report;
}
// ---------- UX helpers ----------
export const HELP_TEXT = [
  "👁️ LightEye — خاص بيك بس",
  "ابعت @username — تقرير تيليجرام",
  "🧩 /all username — الكل | 📸 /ig username — إنستجرام | 🌐 /cross username — عبر المنصات",
  "📱 ابعت رقم معروض أو /phone 01xxxxxxxxx",
  "🛡️ /breach email — فحص تسريب بريدك | /email email — ذكر عام",
  "🔎 /dork username أو /dork example.com — بحث عام | 📊 /index username — TGStat + Telemetr",
  "🌍 /domain example.com | 🐙 /github username | 📊 /status | 🗂️ /collector",
  "معلومات عامة فقط.",
].join("\n");
export function chunkText(text, size = 3900) {
  const out = []; let rest = String(text);
  while (rest.length > size) {
    let cut = rest.lastIndexOf("\n", size);
    if (cut < size / 2) cut = size;
    out.push(rest.slice(0, cut)); rest = rest.slice(cut).replace(/^\n/, "");
  }
  if (rest) out.push(rest);
  return out;
}
export function reportKeyboard(username) {
  const u = String(username).slice(0, 32);
  return { inline_keyboard: [[
    { text: "📊 Stats", callback_data: "analysis:" + u },
    { text: "🔔 Track", callback_data: "track:" + u },
    { text: "🔗 Names", callback_data: "names:" + u },
  ], [
    { text: "👁 Groups", callback_data: "groups:" + u },
    { text: "💬 Messages", callback_data: "messages:" + u },
    { text: "🔎 Analysis", callback_data: "analysis:" + u },
  ], [
    { text: "📢 Channels", callback_data: "channels:" + u },
    { text: "👍 Reputation", callback_data: "reputation:" + u },
    { text: "👥 Friends", callback_data: "friends:" + u },
  ], [
    { text: "😻 Reactions", callback_data: "reactions:" + u },
    { text: "🎁 Gifts", callback_data: "gifts:" + u },
    { text: "🤲 Share", callback_data: "share:" + u },
  ], [
    { text: "🗣 Words frequency", callback_data: "words:" + u },
    { text: "👥 Common groups", callback_data: "common:" + u },
  ], [
    { text: "🧩 الكل", callback_data: "all:" + u },
    { text: "📸 إنستجرام", callback_data: "ig:" + u },
    { text: "🌐 عبر المنصات", callback_data: "cross:" + u },
  ]] };
}
export const MAIN_KEYBOARD = { inline_keyboard: [[
  { text: "📊 الحالة", callback_data: "status" },
  { text: "❓ المساعدة", callback_data: "help" },
]] };

// ---------- Telegram + storage ----------
async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`,
    { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(body), signal: AbortSignal.timeout(10000) })
    .catch(() => null);
  return r ? r.json().catch(() => ({ ok: false })) : { ok: false };
}
async function kvGet(env, k) { try { return env.KV ? JSON.parse(await env.KV.get(k)) : null; } catch { return null; } }
async function kvPut(env, k, v, ttl) {
  if (env.KV) await env.KV.put(k, JSON.stringify(v),
    ttl ? { expirationTtl: ttl } : undefined);
}

async function sendLong(env, chatId, text, extra = {}) {
  const parts = chunkText(text);
  for (let i = 0; i < parts.length; i++)
    await tg(env, "sendMessage", { chat_id: chatId, text: parts[i],
      disable_web_page_preview: true,
      ...(i === parts.length - 1 ? extra : {}) });
}
async function sendResult(env, chatId, result, extraRows = []) {
  const r = typeof result === "string" ? { text: result } : result;
  if (r.photo) await tg(env, "sendPhoto", { chat_id: chatId, photo: r.photo,
    caption: "📷 صورة البروفايل العامة" }).catch(() => null);
  const rows = [...(r.buttons || []), ...(r.resultButtons || []), ...extraRows];
  await sendLong(env, chatId, r.text,
    rows.length ? { reply_markup: mergeKeyboard(rows) } : {});
}
async function lookup(env, username) {
  const [chat, page] = await Promise.all([
    tg(env, "getChat", { chat_id: "@" + username }),
    fetchTmePage(env, username).catch(() => null)]);
  if (!chat.ok && !page) return null;
  const c = chat.ok ? chat.result : { id: null, type: "private",
    username, first_name: page?.name || "", bio: page?.bio || "" };
  let photos = null, memberCount = null, admins = null;
  if (c.type === "private" && c.id) {
    const p = await tg(env, "getUserProfilePhotos", { user_id: c.id, limit: 100 });
    if (p.ok) photos = p.result.total_count;
  } else if (c.id) {
    const [mc, ad] = await Promise.all([
      tg(env, "getChatMemberCount", { chat_id: c.id }),
      tg(env, "getChatAdministrators", { chat_id: c.id })]);
    if (mc.ok) memberCount = mc.result;
    if (ad.ok) admins = ad.result.map(a => a.user);
  }
  const snap = snapshotOf(c, photos);
  const key = "snap:" + (c.id || username.toLowerCase());
  const prev = await kvGet(env, key);
  const history = diffSnapshots(prev?.snap, snap);
  const seen = prev?.seen || [];
  seen.push({ ts: Date.now(), changes: history });
  await kvPut(env, key, { snap, seen: seen.slice(-50), firstSeen: prev?.firstSeen || Date.now() });
  if (c.id) await kvPut(env, "uname:" + username.toLowerCase(), { id: c.id });
  let index = null;
  if (env.DB && !c.id) {
    const u = await env.DB.prepare(
      "SELECT id FROM users WHERE lower(username)=lower(?) LIMIT 1")
      .bind(username).first().catch(() => null);
    if (u?.id) c.id = u.id;
  }
  if (env.DB && c.id) {
    const [msgs, chats, stickers] = await Promise.all([
      env.DB.prepare(
        "SELECT chat_id,chat_title,text,ts,reply_to,mentions,sticker_set FROM messages WHERE user_id=? ORDER BY ts DESC LIMIT 5000")
        .bind(c.id).all().catch(() => ({ results: [] })),
      env.DB.prepare(
        "SELECT DISTINCT chat_title AS title, role FROM memberships WHERE user_id=? LIMIT 30")
        .bind(c.id).all().catch(() => ({ results: [] })),
      env.DB.prepare(
        "SELECT DISTINCT sticker_set FROM messages WHERE user_id=? AND sticker_set IS NOT NULL LIMIT 20")
        .bind(c.id).all().catch(() => ({ results: [] }))]);
    const publicPhones = [];
    for (const m of msgs.results || []) {
      for (const ph of extractPublicContacts(m.text).phones)
        publicPhones.push({ phone: ph, source: m.chat_title });
      if (publicPhones.length >= 3) break;
    }
    index = { messages: msgs.results || [], chats: chats.results || [],
      stickerSets: (stickers.results || []).map(s => s.sticker_set), publicPhones };
  }
  const publicIndex = await fetchQuSou(env, username).catch(() => []);
  const posts = page?.kind === "قناة"
    ? await fetchTmePreview(env, username).catch(() => []) : [];
  const bioLinks = extractLinks([snap.bio, page?.bio].filter(Boolean).join(" "));
  return { text: buildReport({ snap, history, photos, index, memberCount,
      admins, page, posts, publicIndex }),
    photo: page?.photo || "",
    buttons: linkButtons([["فتح في تيليجرام", `https://t.me/${username}`],
      ...publicIndex.filter(h => h.link).slice(0, 4)
        .map(h => ["📢 @" + h.username, h.link]),
      ...bioLinks.slice(0, 5).map(l => {
        try { return [new URL(l).hostname, l]; } catch { return ["رابط النبذة", l]; } })]) };
}

async function lookupSection(env, kind, username) {
  const titles = { groups: "👥 الجروبات", messages: "💬 الرسائل",
    names: "🏷️ الأسماء واليوزرات", channels: "📢 القنوات",
    reputation: "👍 السمعة", friends: "👥 الأصدقاء", gifts: "🎁 الهدايا",
    share: "🤲 مشاركة", words: "🗣 تكرار الكلمات", common: "👥 الجروبات المشتركة",
    track: "🔔 التتبع" };
  const sectionMap = { groups: "groups", messages: "messages", names: "names",
    channels: "groups", reactions: "stats", analysis: "stats",
    reputation: "stats", friends: "common", gifts: "gifts", share: "stats",
    words: "messages", common: "common", track: "stats" };
  const [report, index, fun] = await Promise.all([
    lookup(env, username).catch(() => null),
    lookupTgstat(env, username).catch(() => null),
    fetchFunstat(env, username, sectionMap[kind]).catch(() => null)]);
  const L = [`${titles[kind]} — @${username}`, ""];
  const funText = formatFunstat(fun);
  if (funText) L.push(funText, "");
  if (report?.text) L.push(report.text, "");
  if (index?.text) L.push(index.text);
  if (!report?.text && !index?.text) L.push("لا بيانات عامة مفهرسة لحد دلوقتي.");
  return { text: L.join("\n").slice(0, 3900), photo: report?.photo || "" };
}
// ---------- private owner gate ----------
// Owner = env OWNER_ID (numeric, secret) if set; otherwise one-time claim:
// نور sets secret OWNER_CLAIM_CODE (>=12 chars) at deploy, sends
// "/claim CODE" once in private; owner ID is stored in KV and the code is
// dead forever after (hash recorded). No owner configured = nobody can use it.
export function parseOwnerId(v) {
  const n = Number(v);
  return Number.isSafeInteger(n) && n > 0 ? n : null;
}
async function sha256Hex(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
}
function timingSafeEq(a, b) {
  if (a.length !== b.length) return false;
  let d = 0; for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
export async function resolveOwnerId(env) {
  const fromEnv = parseOwnerId(env.OWNER_ID);
  if (fromEnv) return fromEnv;
  const rec = await kvGet(env, "owner");
  return parseOwnerId(rec?.id);
}
export async function tryClaim(env, userId, code) {
  if (parseOwnerId(env.OWNER_ID)) return { ok: false, reason: "owner_preset" };
  if (await kvGet(env, "owner")) return { ok: false, reason: "already_claimed" };
  const expected = String(env.OWNER_CLAIM_CODE || "");
  if (expected.length < 12) return { ok: false, reason: "no_code_configured" };
  if (!code || !timingSafeEq(await sha256Hex(code), await sha256Hex(expected)))
    return { ok: false, reason: "bad_code" };
  if (!env.KV) return { ok: false, reason: "no_kv" };
  await kvPut(env, "owner", { id: userId, claimedAt: Date.now(),
    codeHash: await sha256Hex(expected) });
  // KV has no CAS: re-read to catch a simultaneous claim landing after ours.
  const after = await kvGet(env, "owner");
  if (parseOwnerId(after?.id) !== userId) return { ok: false, reason: "claim_race" };
  return { ok: true };
}
const DENY = "🔒 البوت ده خاص بصاحبه بس.";
const UNLINKED = "🔒 البوت خاص ولسه مش مربوط بصاحبه.";

// Collector: ONLY groups the owner personally added/allowed the bot in
// (allowlist in KV via my_chat_member actor check or /allowhere by owner).
async function collect(env, msg) {
  if (!env.DB || !msg.from || msg.chat.type === "private") return;
  if (!(await kvGet(env, "allowchat:" + msg.chat.id))) return;
  const mentions = (msg.entities || []).filter(e => e.type === "mention").length;
  await env.DB.batch([
    env.DB.prepare("INSERT OR IGNORE INTO users(id,username,name,first_seen,last_seen) VALUES(?,?,?,?,?)")
      .bind(msg.from.id, msg.from.username || "", msg.from.first_name || "", msg.date, msg.date),
    env.DB.prepare("UPDATE users SET username=?,name=?,last_seen=? WHERE id=?")
      .bind(msg.from.username || "", msg.from.first_name || "", msg.date, msg.from.id),
    env.DB.prepare("INSERT OR IGNORE INTO memberships(user_id,chat_id,chat_title,role) VALUES(?,?,?,?)")
      .bind(msg.from.id, msg.chat.id, msg.chat.title || "", "member"),
    env.DB.prepare("INSERT INTO messages(user_id,chat_id,chat_title,text,ts,reply_to,mentions,sticker_set) VALUES(?,?,?,?,?,?,?,?)")
      .bind(msg.from.id, msg.chat.id, msg.chat.title || "", (msg.text || msg.caption || "").slice(0, 1000),
        msg.date, msg.reply_to_message ? 1 : 0, mentions, msg.sticker?.set_name || null),
  ]).catch(() => null);
  if (Math.random() < 0.01)
    await env.DB.prepare("DELETE FROM messages WHERE ts < ?")
      .bind(Math.floor(Date.now() / 1000) - 180 * 86400).run().catch(() => null);
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (req.method === "GET") return new Response("ok " + VERSION);
    // Fail closed: without WEBHOOK_SECRET anyone could forge owner updates.
    const given = req.headers.get("x-telegram-bot-api-secret-token") || "";
    if (!env.WEBHOOK_SECRET || !timingSafeEq(given, String(env.WEBHOOK_SECRET)))
      return new Response("forbidden", { status: 403 });
    const update = await req.json().catch(() => null);
    if (!update) return new Response("ok");
    const work = (async () => { try {
      if (update.update_id != null && env.KV) {
        const seenKey = "upd:" + update.update_id;
        if (await kvGet(env, seenKey)) return;
        await kvPut(env, seenKey, 1, 3600);
      }
      const ownerId = await resolveOwnerId(env);
      const cb = update.callback_query;
      if (cb?.from && cb.message?.chat?.type === "private") {
        await tg(env, "answerCallbackQuery", { callback_query_id: cb.id });
        if (!ownerId || cb.from.id !== ownerId) return;
        const data = String(cb.data || "");
        if (data === "help") {
          await tg(env, "sendMessage", { chat_id: cb.message.chat.id,
            text: HELP_TEXT, reply_markup: MAIN_KEYBOARD });
        } else if (data === "status") {
          const q = (await kvGet(env, "hiker:quota")) || { used: 0, disabled: false };
          await tg(env, "sendMessage", { chat_id: cb.message.chat.id, text:
            `الحالة: خاص بالمالك ✅\nHikerAPI المجاني: ${q.used}/${HIKER_FREE_LIMIT}${q.disabled ? " (مقفل)" : ""}` });
        } else {
          const m = data.match(/^(cross|ig|all|dork|tgstat|groups|messages|names|channels|reactions|analysis|reputation|friends|gifts|share|words|common|track):([A-Za-z0-9_.-]{3,32})$/);
          if (m) {
            const [, kind, u] = m;
            await tg(env, "sendMessage", { chat_id: cb.message.chat.id,
              text: "⏳ جار البحث…" });
            let out;
            if (["groups","messages","names","channels","reactions","analysis","reputation","friends","gifts","share","words","common","track"].includes(kind))
              out = await lookupSection(env, kind, u);
            else if (kind === "tgstat") out = await lookupTgstat(env, u);
            else if (kind === "dork") out = await lookupDork(env,
              { kind: "username", target: u.toLowerCase() });
            else if (kind === "ig") out = await lookupIg(env, u.toLowerCase());
            else if (kind === "cross") { const cross = await checkCrossPlatform(env, u);
              await enrichCross(env, u, cross.likely).catch(() => null);
              out = { text: buildCrossReport(cross), buttons: crossButtons(cross) }; }
            else {
              const [tgR, cross] = await Promise.all([
                lookup(env, u).catch(() => null), checkCrossPlatform(env, u)]);
              await enrichCross(env, u, cross.likely).catch(() => null);
              out = { photo: tgR?.photo || "",
                text: (tgR?.text || `تيليجرام: مش لاقي @${u} عامًا.`) + "\n\n" +
                  buildCrossReport(cross) + "\n\n" +
                  igFallbackReport(u, "📸 إنستجرام: دوس زر إنستجرام للتقرير."),
                buttons: [...(tgR?.buttons || []), ...crossButtons(cross)] };
            }
            await sendResult(env, cb.message.chat.id, out,
              kind === "dork" || kind === "tgstat" ? [] : reportKeyboard(u).inline_keyboard);
          }
        }
        return;
      }
      // Bot added/removed: only owner-added groups are allowlisted for the
      // collector; anyone else adding it -> leave immediately, collect nothing.
      const mcm = update.my_chat_member;
      if (mcm?.chat && mcm.chat.type !== "private") {
        const st = mcm.new_chat_member?.status;
        if (st === "member" || st === "administrator") {
          if (ownerId && mcm.from?.id === ownerId)
            await kvPut(env, "allowchat:" + mcm.chat.id,
              { title: mcm.chat.title || "", addedBy: ownerId, ts: Date.now() });
          else await tg(env, "leaveChat", { chat_id: mcm.chat.id });
        } else if (st === "left" || st === "kicked") {
          if (env.KV) await env.KV.delete("allowchat:" + mcm.chat.id);
        }
        return;
      }
      const msg = update.message;
      if (!msg?.from) return;
      const text = (msg.text || "").trim();
      const isOwner = ownerId !== null && msg.from.id === ownerId;
      if (msg.chat.type !== "private") {
        if (isOwner && text === "/allowhere") {
          await kvPut(env, "allowchat:" + msg.chat.id,
            { title: msg.chat.title || "", addedBy: ownerId, ts: Date.now() });
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "✅ الجروب ده بقى مسموح للمجمّع." });
          return;
        }
        if (isOwner && text === "/disallowhere") {
          if (env.KV) await env.KV.delete("allowchat:" + msg.chat.id);
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "⛔ اتشال الجروب من المجمّع." });
          return;
        }
        await collect(env, msg); // allowlist-checked inside; silent otherwise
        return;
      }
      // private: claim flow only while unlinked and no OWNER_ID preset
      const claim = text.match(/^\/(?:claim|start)\s+(\S{12,})$/);
      if (!ownerId && claim) {
        const r = await tryClaim(env, msg.from.id, claim[1]);
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: r.ok
          ? "✅ اتربط البوت بيك وبقى خاص بيك أنت بس. ابعت /help."
          : UNLINKED });
        return;
      }
      if (!isOwner) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id,
          text: ownerId ? DENY : UNLINKED });
        return;
      }
      if (text === "/start" || text === "/help") {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: HELP_TEXT,
          reply_markup: MAIN_KEYBOARD });
        return;
      }
      if (text === "/collector") {
        let names = [];
        if (env.KV?.list) {
          const listed = await env.KV.list({ prefix: "allowchat:" }).catch(() => null);
          for (const k of (listed?.keys || []).slice(0, 30)) {
            const rec = await kvGet(env, k.name).catch(() => null);
            names.push("• " + (rec?.title || k.name.replace("allowchat:", "")));
          }
        }
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: names.length
          ? "🗂️ جروبات المجمّع المسموحة (البوت عضو فيها ويرصد منها):\n" + names.join("\n")
          : "🗂️ لا جروبات مسموحة بعد. ضيف البوت بنفسك لأي جروب عام يهمك فيبدأ الرصد فورًا، أو اكتب /allowhere داخل الجروب." });
        return;
      }
      if (text === "/whoami") {
        await tg(env, "sendMessage", { chat_id: msg.chat.id,
          text: "رقم حسابك: " + msg.from.id });
        return;
      }
      if (text === "/status" || text === "/quota") {
        const q = (await kvGet(env, "hiker:quota")) || { used: 0, disabled: false };
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text:
          `الحالة: خاص بالمالك ✅\nHikerAPI المجاني: ${q.used}/${HIKER_FREE_LIMIT}${q.disabled ? " (مقفل)" : ""}` });
        return;
      }
      const rlKey = "rl:" + msg.from.id + ":" + Math.floor(Date.now() / 60000);
      const rl = (await kvGet(env, rlKey)) || 0;
      if (rl >= 10) { await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "استنى دقيقة وكمل." }); return; }
      await kvPut(env, rlKey, rl + 1, 180);
      const indexM = text.match(/^\/(?:index|tgstat|telemetr)\s+@?([A-Za-z][A-Za-z0-9_]{3,31})$/i);
      if (/^\/(?:index|tgstat|telemetr)\b/i.test(text)) {
        if (!indexM) {
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "ابعت /index username" });
          return;
        }
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, await lookupTgstat(env, indexM[1]));
        return;
      }
      if (/^\/dork\b/i.test(text)) {
        const dorkIn = parseDorkInput(text);
        if (!dorkIn) {
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "ابعت /dork username أو /dork example.com" });
          return;
        }
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, await lookupDork(env, dorkIn));
        return;
      }
      const domain = /^\/(?:domain|dns|whois|rdap)\s+/i.test(text)
        ? parseDomain(text) : null;
      if (/^\/(?:domain|dns|whois|rdap)\s+/i.test(text)) {
        if (!domain) {
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "ابعت دومين صحيح زي /domain example.com" });
          return;
        }
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, { text: await lookupDomain(env, domain),
          buttons: linkButtons(domainLinks(domain)) });
        return;
      }
      const ghUser = parseGithubUsername(text);
      if (ghUser) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, { text: await lookupGithub(env, ghUser),
          buttons: linkButtons([["GitHub", `https://github.com/${ghUser}`]]) },
          reportKeyboard(ghUser).inline_keyboard);
        return;
      }
      const crossM = text.match(/^\/(?:all|cross)\s+@?([A-Za-z0-9_.-]{3,32})$/i);
      if (crossM) {
        const u = crossM[1];
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        let out;
        if (text.toLowerCase().startsWith("/all")) {
          const [tgR, cross] = await Promise.all([
            lookup(env, u).catch(() => null), checkCrossPlatform(env, u)]);
          await enrichCross(env, u, cross.likely).catch(() => null);
          out = { photo: tgR?.photo || "",
            text: (tgR?.text || `تيليجرام: مش لاقي @${u} عامًا.`) + "\n\n" +
              buildCrossReport(cross) + "\n\n" +
              igFallbackReport(u, "📸 إنستجرام: دوس زر إنستجرام للتقرير."),
            buttons: [...(tgR?.buttons || []), ...crossButtons(cross)] };
        } else { const cross = await checkCrossPlatform(env, u);
          await enrichCross(env, u, cross.likely).catch(() => null);
          out = { text: buildCrossReport(cross), buttons: crossButtons(cross) }; }
        await sendResult(env, msg.chat.id, out, reportKeyboard(u).inline_keyboard);
        return;
      }
      const igUser = parseIgUsername(text);
      if (igUser) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, await lookupIg(env, igUser),
          reportKeyboard(igUser).inline_keyboard);
        return;
      }
      const emailIn = parseEmailInput(text);
      if (emailIn) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id, await lookupEmail(env, emailIn));
        return;
      }
      const phone = parsePhoneInput(text);
      if (phone) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendResult(env, msg.chat.id,
          await lookupPhone(env, phone, "رقم أدخلته بنفسك"));
        return;
      }
      const username = parseUsername(text);
      if (!username) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "ابعت يوزر زي @username أو رابط t.me/username أو رقم معروض زي 01xxxxxxxxx" });
        return;
      }
      await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
      const report = await lookup(env, username);
      await sendResult(env, msg.chat.id,
        report || `مش لاقي @${username} — يوزر غلط أو الحساب مش عام.`,
        reportKeyboard(username).inline_keyboard);
    } catch (e) {
      try {
        const oid = await resolveOwnerId(env);
        if (oid) await tg(env, "sendMessage", { chat_id: oid,
          text: "⚠️ حصل خطأ داخلي واتسجل. جرّب تاني، ولو اتكرر قولي." });
      } catch {}
    } })();
    // Ack Telegram immediately; work continues via ctx.waitUntil.
    if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(work);
    else await work;
    return new Response("ok");
  },
};
