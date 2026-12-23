// Telegram Public-OSINT Bot — Cloudflare Worker candidate v1 (2026-12-23)
// Public data only. No leaks, no private chats, no phone/location unless
// the person publicly posted it (bio or indexed public message, sourced).
// Ideas adapted (not copied) from open-source research: Telerecon,
// Telepathy, tgsint-bot, Maigret, SangMata-style history tracking.
export const VERSION = "tg-osint-v8-tgphone-20261223";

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
  const hours = Array(24).fill(0); const chats = new Map(); let replies = 0, mentions = 0;
  for (const m of messages) {
    hours[new Date(m.ts * 1000).getUTCHours()]++;
    chats.set(m.chat_title || String(m.chat_id), (chats.get(m.chat_title || String(m.chat_id)) || 0) + 1);
    if (m.reply_to) replies++;
    if (m.mentions) mentions += m.mentions;
  }
  const peak = hours.indexOf(Math.max(...hours));
  return { total: messages.length, peakHourUTC: messages.length ? peak : null,
    topChats: [...chats.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8), replies, mentions };
}

// ---------- phone public search (displayed/input numbers only) ----------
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
  const eg = d.startsWith("20") && d.length === 12;
  return { digits: d, e164: "+" + d, local: eg ? "0" + d.slice(2) : "",
    country: eg ? "مصر (+20)" : "+" + d.slice(0, Math.max(1, d.length - 10)),
    carrier: eg ? (carriers[d.slice(0, 4)] || "مشغّل مصري غير معروف من البادئة") : "" };
}
export function parsePhoneInput(text) {
  const t = String(text || "").trim();
  const m = t.match(/^\/(?:phone|num|رقم)\s+(.+)$/i) || t.match(/^phone:\s*(.+)$/i);
  const cand = m ? m[1] : t;
  if (!m && !/^[+()\d][\d\s\-()]{8,20}$/.test(cand)) return null;
  return normalizePhone(cand);
}
export function phoneSearchLinks(ph) {
  const exact = [ph.e164, ph.local, ph.digits].filter(Boolean)
    .map(x => '"' + x + '"').join(" OR ");
  const q = encodeURIComponent(exact);
  return [
    ["واتساب", `https://wa.me/${ph.digits}`],
    ["تيليجرام", `https://t.me/+${ph.digits}`],
    ["Google (ذكر عام للرقم)", `https://www.google.com/search?q=${q}`],
    ["Bing", `https://www.bing.com/search?q=${q}`],
    ["Yandex", `https://yandex.com/search/?text=${q}`],
    ["GetContact (عام)", `https://www.getcontact.com/search?phoneNumber=${ph.digits}`],
    ["Truecaller (عام)", `https://www.truecaller.com/search/eg/${ph.local || ph.digits}`],
  ];
}
export function buildPhoneReport(ph, source = "") {
  const L = [`📱 بحث رقم معروض/مُدخل: ${ph.e164}`];
  if (source) L.push(`• المصدر: ${source}`);
  if (ph.local) L.push(`• الصيغة المحلية: ${ph.local}`);
  L.push(`• الدولة من الكود: ${ph.country}`);
  if (ph.carrier) L.push(`• المشغّل الأصلي من البادئة: ${ph.carrier} (قد يتغير مع نقل الرقم بين الشبكات)`);
  L.push(`• بحث عام بالرقم:\n${phoneSearchLinks(ph).map(([n, u]) => `  ${n}: ${u}`).join("\n")}`);
  L.push("ℹ️ روابط بحث في المنشور علنًا فقط — لا تسريبات ولا بيانات خاصة.");
  return L.join("\n");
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
export function publicSearchLinks(username) {
  const q = encodeURIComponent(username);
  return [
    ["TGStat", `https://tgstat.com/search?q=${q}`],
    ["Telemetr", `https://telemetr.io/en/search/?q=${q}`],
    ["QuSou", `https://qusou.app/?q=${q}`],
    ["t.me", `https://t.me/${username}`],
    ["tgfind", `https://tgfind.io/search?q=${q}`],
    ["Google", `https://www.google.com/search?q=${encodeURIComponent('"' + username + '" telegram')}`],
    ["Bing", `https://www.bing.com/search?q=${encodeURIComponent('"' + username + '"')}`],
    ["DuckDuckGo", `https://duckduckgo.com/?q=${encodeURIComponent('"' + username + '"')}`],
    ["Yandex", `https://yandex.com/search/?text=${encodeURIComponent('"' + username + '"')}`],
  ];
}
export function buildReport({ snap, history, photos, index, memberCount, admins, page }) {
  const L = [];
  L.push(`🔍 تقرير تيليجرام عام: @${snap.username || page?.username || "—"}`);
  if (page) {
    L.push(`• النوع من صفحة t.me العامة: ${page.kind}${page.extra ? " — " + page.extra : ""}`);
    if (page.name && page.name !== snap.name) L.push(`• الاسم المعروض: ${page.name}`);
    if (page.bio && page.bio !== snap.bio) L.push(`• النبذة المعروضة: ${page.bio.slice(0, 300)}`);
    if (page.photo) L.push(`• صورة البروفايل العامة: ${page.photo}`);
    if (page.preview) L.push(`• معاينة القناة العامة: ${page.preview}`);
  }
  if (snap.id) L.push(`• النوع (Bot API): ${snap.type}${snap.isBot ? " (بوت)" : ""} | ID: ${snap.id}`);
  if (snap.name) L.push(`• الاسم: ${snap.name}`);
  if (snap.usernames.length > 1) L.push(`• يوزرات نشطة: ${snap.usernames.map(u => "@" + u).join(" ")}`);
  if (snap.bio) L.push(`• النبذة: ${snap.bio.slice(0, 300)}`);
  const links = extractLinks(snap.bio);
  if (links.length) L.push(`• روابط النبذة:\n${links.map(l => "  " + l).join("\n")}`);
  const contacts = extractPublicContacts([snap.bio, page?.bio].filter(Boolean).join(" "));
  for (const ph of contacts.phones) {
    const n = normalizePhone(ph);
    if (n) L.push(buildPhoneReport(n, "منشور في نبذة تيليجرام بنفسه"));
  }
  if (contacts.locations.length) L.push(`• موقع مذكور في النبذة: ${contacts.locations.join("، ")}`);
  if (memberCount) L.push(`• الأعضاء/المشتركون: ${memberCount}`);
  if (admins?.length) L.push(`• أدمن ظاهرون: ${admins.map(a => "@" + (a.username || a.first_name)).join(" ")}`);
  if (photos != null) L.push(`• صور البروفايل الظاهرة: ${photos}`);
  if (history?.length) L.push(`• سجل الرصد:\n${history.map(h => "  " + h).join("\n")}`);
  if (index) {
    const a = activityStats(index.messages || []);
    L.push(`• 🗂️ المجمّع (جروباتك المسموحة): ${index.messages?.length || 0} رسالة مرصودة`);
    L.push(`• في الفهرس العام: ${a.total} رسالة، ردود ${a.replies}، منشنات ${a.mentions}` +
      (a.peakHourUTC != null ? `، ذروة نشاط ${a.peakHourUTC}:00 UTC` : ""));
    if (a.topChats.length) L.push(`• أكثر الجروبات ظهورًا:\n${a.topChats.map(([c, n]) => `  ${c} (${n})`).join("\n")}`);
    if (index.chats?.length) L.push(`• جروبات/قنوات مرصودة:\n${index.chats.slice(0, 10).map(c => `  ${c.title} — ${c.role}`).join("\n")}`);
    if (index.stickerSets?.length) L.push(`• حزم ملصقات استخدمها علنًا: ${index.stickerSets.join("، ")}`);
    for (const p of index.publicPhones || []) {
      const n = normalizePhone(p.phone);
      if (n) L.push(buildPhoneReport(n, `نشره بنفسه في ${p.source}`));
    }
    const recent = (index.messages || []).slice(0, 5);
    if (recent.length) L.push(`• أحدث رسائل عامة مرصودة:\n${recent.map(m => `  [${m.chat_title}] ${(m.text || "").slice(0, 120)}`).join("\n")}`);
  } else L.push("• الفهرس: لا رصد سابق — التاريخ يتراكم من اليوم (انظر README).");
  L.push(`• بحث عام إضافي:\n${publicSearchLinks(snap.username).map(([n, u]) => `  ${n}: ${u}`).join("\n")}`);
  L.push("ℹ️ معلومات عامة فقط — لا خاص ولا تسريبات.");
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
  if (profile.externalUrl) L.push(`• رابط خارجي: ${profile.externalUrl}`);
  const links = extractLinks(profile.bio);
  if (links.length) L.push(`• روابط النبذة:\n${links.map(l => "  " + l).join("\n")}`);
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
    `  ${p.code ? "instagram.com/p/" + p.code : "منشور"} — ❤️${p.likes ?? "—"} 💬${p.comments ?? "—"}${p.location ? " 📍" + p.location : ""}${p.caption ? " | " + p.caption.slice(0, 80) : ""}`).join("\n")}`);
  if (quota) L.push(`• طلبات HikerAPI المجانية المستهلكة: ${quota.used}/${quota.limit} (المتبقي ${Math.max(0, quota.limit - quota.used)})`);
  if (notice) L.push(notice);
  L.push(`• روابط مجانية:\n${igFallbackLinks(profile.username).map(([n, u]) => `  ${n}: ${u}`).join("\n")}`);
  L.push("ℹ️ معلومات عامة فقط — لا خاص ولا تسريبات.");
  return L.join("\n").slice(0, 4000);
}
export function igFallbackReport(username, notice) {
  return [`📸 بحث إنستجرام: @${username}`, notice,
    `• روابط مجانية للبروفايل العام:\n${igFallbackLinks(username).map(([n, u]) => `  ${n}: ${u}`).join("\n")}`,
    "ℹ️ معلومات عامة فقط — لا خاص ولا تسريبات."].join("\n");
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
  if (cached && Date.now() - cached.ts < 86400000) return cached.report + "\n♻️ من الكاش — صفر طلبات.";
  if (!env.HIKERAPI_KEY)
    return igFallbackReport(username, "ℹ️ مفتاح HikerAPI المجاني مش مفعّل — دي الروابط المجانية. فعّله من hikerapi.com (100 طلب مجانًا) وحطه كسر HIKERAPI_KEY.");
  // Profile (1 request) + posts (1 request) = 2 per fresh public lookup.
  let q = await reserveHikerQuota(env, 1);
  if (!q.ok) return igFallbackReport(username, `⛔ خلصت الطلبات المجانية (${q.used}/${q.limit}) — اتقفل HikerAPI نهائيًا ومش هندفع. دي البدائل المجانية.`);
  const prof = await hikerGet(env, "/v2/user/by/username", { username });
  if (prof.status !== 200 || !prof.data)
    return igFallbackReport(username, `⚠️ HikerAPI رد ${prof.status} (اتحسب طلب) — دي البدائل المجانية. المتبقي ${q.limit - q.used}.`);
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
  await kvPut(env, "igcache:" + username, { ts: Date.now(), report });
  return report;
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
export function buildCrossReport(cross) {
  const L = [`🌐 نفس اليوزر عبر المنصات: @${cross.username}`,
    `اتفحص ${cross.results.length}/${cross.totalSites || cross.results.length} موقعًا عامًا — محتمل الوجود ${cross.likely.length}، غير موجود غالبًا ${cross.absent}، غير مؤكد ${cross.unknown}.`];
  if (cross.remaining) L.push(`⏳ باقي ${cross.remaining} موقعًا — ابعت /cross ${cross.username} تاني أو دوس «أكمل الفحص» عشان يكمل من غير ما يتجاوز حد الطلبات المجاني.`);
  if (cross.likely.length) L.push(`• بروفايلات محتملة (راجعها بنفسك، مش إثبات هوية):\n${cross.likely.map(r => `  ${r.name}: ${r.url}`).join("\n")}`);
  L.push(`• صيغ بديلة للبحث: ${usernameVariants(cross.username).join("، ")}`);
  L.push(`• بحث أوسع: WhatsMyName https://whatsmyname.app/?q=${encodeURIComponent(cross.username)}`);
  if (cross.cached) L.push("♻️ من الكاش (24 ساعة).");
  L.push("ℹ️ وجود نفس اليوزر لا يعني نفس الشخص.");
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
  L.push(`• روابط عامة:\n${domainLinks(domain).map(([n, u]) => `  ${n}: ${u}`).join("\n")}`);
  L.push("ℹ️ DNS/RDAP عام فقط — لا بيانات مسجّل خاصة ولا تسريبات.");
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
  if (profile.blog) L.push(`• موقع: ${profile.blog}`);
  if (profile.twitter) L.push(`• X معلن: https://x.com/${profile.twitter}`);
  L.push(`• متابِعون: ${profile.followers ?? "—"} | بيتابع: ${profile.following ?? "—"} | Repos عامة: ${profile.repos ?? "—"} | Gists: ${profile.gists ?? "—"}`);
  if (profile.created) L.push(`• إنشاء الحساب: ${profile.created.slice(0, 10)}`);
  if (orgs?.length) L.push(`• منظمات عامة: ${orgs.map(o => "@" + o).join(" ")}`);
  if (repos?.length) L.push(`• أحدث Repos عامة:\n${repos.slice(0, 5).map(r =>
    `  ${r.name} ⭐${r.stars ?? 0}${r.language ? " " + r.language : ""} — ${r.url}`).join("\n")}`);
  L.push(`• البروفايل: ${profile.url}`);
  L.push("ℹ️ GitHub API العام فقط — لا بريد مستخرج ولا بيانات خاصة.");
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
export function parseDorkTerm(text) {
  const m = String(text || "").trim().match(/^\/(?:dork|dorks)\s+(.{2,80})$/i);
  if (!m) return null;
  const term = m[1].trim().replace(/["<>]/g, "");
  return term.length >= 2 ? term : null;
}
export function buildDorkLinks(term) {
  const domain = parseDomain(term);
  const quoted = `"${term}"`;
  const queries = domain ? [
    ["صفحات الدومين", `site:${domain}`],
    ["ملفات عامة", `site:${domain} filetype:pdf`],
    ["روابط خارجية", `"${domain}" -site:${domain}`],
    ["ذكر الدومين", quoted],
  ] : [
    ["ذكر اليوزر/الاسم", quoted],
    ["تيليجرام", `${quoted} site:t.me`],
    ["إنستجرام", `${quoted} site:instagram.com`],
    ["GitHub", `${quoted} site:github.com`],
    ["ملفات عامة", `${quoted} filetype:pdf`],
    ["في الرابط", `inurl:${term.replace(/\s+/g, "")}`],
  ];
  return queries.map(([label, q]) => [label, q,
    `https://www.google.com/search?q=${encodeURIComponent(q)}`,
    `https://www.bing.com/search?q=${encodeURIComponent(q)}`,
    `https://duckduckgo.com/?q=${encodeURIComponent(q)}`]);
}
export function buildDorkReport(term) {
  const L = [`🔎 روابط بحث عام (Dorks آمنة): ${term}`];
  for (const [label, q, google, bing, ddg] of buildDorkLinks(term))
    L.push(`• ${label}: ${q}\n  Google: ${google}\n  Bing: ${bing}\n  DuckDuckGo: ${ddg}`);
  L.push("ℹ️ روابط بحث في المحتوى العام فقط — لا كلمات مرور ولا تسريبات ولا ملفات خاصة.");
  return L.join("\n").slice(0, 4000);
}

// ---------- UX helpers ----------
export const HELP_TEXT = [
  "👁️ LightEye — بحث المعلومات العامة (خاص بيك بس)",
  "",
  "🔍 تيليجرام: ابعت @username أو رابط t.me/username — الاسم والنبذة والصورة والقناة",
  "📱 رقم معروض: ابعت الرقم أو /phone 01xxxxxxxxx — مشغّل وبحث عام",
  "📸 إنستجرام: /ig username أو رابط instagram.com/username",
  "🌐 نفس اليوزر عبر 73 منصة: /cross username",
  "🌍 دومين: /domain example.com — DNS/RDAP/WHOIS عام",
  "🐙 GitHub: /github username — بروفايل وRepos عامة",
  "🔎 روابط بحث: /dork username أو /dork example.com",
  "🧩 الكل في تقرير واحد: /all username",
  "📊 /status — الحصة والفهرس | 🪪 /whoami — رقم حسابك",
  "👥 في جروب عام ضفته بنفسك: /allowhere للمجمّع، /disallowhere للإيقاف",
  "",
  "ℹ️ معلومات عامة فقط — لا محادثات خاصة ولا تسريبات ولا دفع أبدًا.",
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
  return { inline_keyboard: [
    [
      { text: "🌐 عبر المنصات", callback_data: "cross:" + u },
      { text: "📸 إنستجرام", callback_data: "ig:" + u },
      { text: "🧩 الكل", callback_data: "all:" + u },
    ],
    [
      { text: "⏳ أكمل الفحص", callback_data: "cross:" + u },
      { text: "🐙 GitHub", callback_data: "github:" + u },
      { text: "🔎 Dorks", callback_data: "dork:" + u },
    ],
  ] };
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
        "SELECT chat_id,chat_title,text,ts,reply_to,mentions FROM messages WHERE user_id=? ORDER BY ts DESC LIMIT 500")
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
  return buildReport({ snap, history, photos, index, memberCount, admins, page });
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
          const m = data.match(/^(cross|ig|all|github|dork):([A-Za-z0-9_.-]{3,32})$/);
          if (m) {
            const [, kind, u] = m;
            await tg(env, "sendMessage", { chat_id: cb.message.chat.id,
              text: "⏳ جار البحث…" });
            let out;
            if (kind === "github") out = await lookupGithub(env, u);
            else if (kind === "dork") out = buildDorkReport(u);
            else if (kind === "ig") out = await lookupIg(env, u.toLowerCase());
            else if (kind === "cross") out = buildCrossReport(await checkCrossPlatform(env, u));
            else {
              const [tgReport, cross] = await Promise.all([
                lookup(env, u).catch(() => null), checkCrossPlatform(env, u)]);
              out = (tgReport || `تيليجرام: مش لاقي @${u} عامًا.`) + "\n\n" +
                buildCrossReport(cross) + "\n\n" +
                igFallbackReport(u, "📸 إنستجرام (روابط مجانية؛ /ig للتقرير الكامل):");
            }
            await sendLong(env, cb.message.chat.id, out,
              { reply_markup: reportKeyboard(u) });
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
      const domain = /^\/(?:domain|dns|whois|rdap)\s+/i.test(text)
        ? parseDomain(text) : null;
      if (/^\/(?:domain|dns|whois|rdap)\s+/i.test(text)) {
        if (!domain) {
          await tg(env, "sendMessage", { chat_id: msg.chat.id,
            text: "ابعت دومين صحيح زي /domain example.com" });
          return;
        }
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendLong(env, msg.chat.id, await lookupDomain(env, domain));
        return;
      }
      const ghUser = parseGithubUsername(text);
      if (ghUser) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendLong(env, msg.chat.id, await lookupGithub(env, ghUser),
          { reply_markup: reportKeyboard(ghUser) });
        return;
      }
      const dorkTerm = parseDorkTerm(text);
      if (dorkTerm) {
        await sendLong(env, msg.chat.id, buildDorkReport(dorkTerm));
        return;
      }
      const crossM = text.match(/^\/(?:all|cross)\s+@?([A-Za-z0-9_.-]{3,32})$/i);
      if (crossM) {
        const u = crossM[1];
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        let out;
        if (text.toLowerCase().startsWith("/all")) {
          const [tgReport, cross] = await Promise.all([
            lookup(env, u).catch(() => null), checkCrossPlatform(env, u)]);
          out = (tgReport || `تيليجرام: مش لاقي @${u} عامًا.`) + "\n\n" +
            buildCrossReport(cross) + "\n\n" +
            igFallbackReport(u, "📸 إنستجرام (روابط مجانية؛ /ig للتقرير الكامل):");
        } else out = buildCrossReport(await checkCrossPlatform(env, u));
        await sendLong(env, msg.chat.id, out, { reply_markup: reportKeyboard(u) });
        return;
      }
      const igUser = parseIgUsername(text);
      if (igUser) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
        await sendLong(env, msg.chat.id, await lookupIg(env, igUser),
          { reply_markup: reportKeyboard(igUser) });
        return;
      }
      const phone = parsePhoneInput(text);
      if (phone) {
        await sendLong(env, msg.chat.id, buildPhoneReport(phone, "رقم أدخلته بنفسك"));
        return;
      }
      const username = parseUsername(text);
      if (!username) {
        await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "ابعت يوزر زي @username أو رابط t.me/username أو رقم معروض زي 01xxxxxxxxx" });
        return;
      }
      await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "⏳ جار البحث…" });
      const report = await lookup(env, username);
      await sendLong(env, msg.chat.id,
        report || `مش لاقي @${username} — يوزر غلط أو الحساب مش عام.`,
        { reply_markup: reportKeyboard(username) });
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
