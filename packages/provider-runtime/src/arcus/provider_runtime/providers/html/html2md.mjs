#!/usr/bin/env node
// html2md.mjs — Convert HTML to readable markdown. Zero dependencies.
//
// Usage:
//   echo "<html>..." | node html2md.mjs
//   node html2md.mjs < file.html
//   node html2md.mjs --url https://example.com
//   node html2md.mjs --url https://example.com --title-only
//   node html2md.mjs --base-url https://example.com < page.html   (stdin HTML,
//     links resolved against the base URL; never fetches)

import { stdin, stdout, argv } from 'node:process';

const args = argv.slice(2);
const urlFlag = args.indexOf('--url');
const titleOnly = args.includes('--title-only');
const url = urlFlag !== -1 ? args[urlFlag + 1] : null;
const baseFlag = args.indexOf('--base-url');
const baseUrl = baseFlag !== -1 ? args[baseFlag + 1] : url;
// --videos: also write the page's embedded videos to stderr, one line
// "ARCUS_VIDEOS <json list>" (#29).
const wantVideos = args.includes('--videos');

async function getHtml() {
  if (url) {
    const res = await fetch(url, {
      headers: { 'User-Agent': 'Mozilla/5.0 (compatible; KBCapture/1.0)' },
      redirect: 'follow',
      signal: AbortSignal.timeout(15000),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status} ${res.statusText}`);
    return await res.text();
  }
  // Read from stdin
  const chunks = [];
  for await (const chunk of stdin) chunks.push(chunk);
  return Buffer.concat(chunks).toString('utf-8');
}

// The page title, as markdown text (#23): decoded once and escaped. One
// forward look for the first <title> and its close (#22): a regex retrying
// from every unclosed "<title" would be quadratic.
function extractTitle(html) {
  const open = /<title(?![\w-])/i.exec(html);
  if (!open) return '';
  const gt = html.indexOf('>', open.index);
  if (gt === -1) return '';
  const closeRe = /<\/title\s*>/gi;
  closeRe.lastIndex = gt + 1;
  const c = closeRe.exec(html);
  if (!c) return '';
  return escapeText(decodeEntities(html.slice(gt + 1, c.index).replace(MARK_RE, '')).replace(/\s+/g, ' ').trim());
}

// Resolve a possibly-relative URL against the page's base URL. Falls back to
// returning the src unchanged if baseUrl is absent or resolution fails (e.g.
// data: URIs, fragment-only links). Absolute URLs pass through untouched.
function resolveUrl(src, baseUrl) {
  if (!src) return src;
  if (/^(https?:|data:|mailto:|tel:|#)/i.test(src)) return src;
  if (src.startsWith('//')) return 'https:' + src;
  if (!baseUrl) return src;
  try {
    return new URL(src, baseUrl).href;
  } catch {
    return src;
  }
}

// Content-root choice (#10). The first <article>/<main> is the usual content
// root, but on component-CMS pages (Adobe AEM "insights") it is a small hero/
// teaser with the body in sibling containers after it, and on index pages it
// is one post of many. When the chosen root holds under THIN_ROOT_RATIO of the
// page's visible text on a page with at least THIN_ROOT_MIN_BODY characters,
// convert the whole body instead (chrome is stripped below either way).
// Mirrored by _pick_main_text in _athena_fetch_page.py.
const THIN_ROOT_RATIO = 0.3;
const THIN_ROOT_MIN_BODY = 1000;
// Page chrome, removed with its whole subtree: these elements, and any element
// whose ARIA role marks it as navigation, banner, footer (contentinfo) or a
// dialog (consent panels, "you're leaving" interstitials). Nesting is counted,
// so a <nav> holding another <nav> is removed whole, not up to the inner close.
// Mirrored by _DROP_CHROME_JS in _athena_fetch_page.py.
const CHROME_TAGS = ['script', 'style', 'nav', 'header', 'footer', 'aside', 'noscript', 'svg', 'iframe'];
const RAW_TEXT_TAGS = new Set(['script', 'style', 'noscript']);
const CHROME_OPEN_RE = new RegExp(
  `<(${CHROME_TAGS.join('|')})(?![\\w-])[^>]*>` +
  `|<([a-z][a-z0-9-]*)(?![\\w-])[^>]*(?<![\\w-])role\\s*=\\s*["']?(?:navigation|banner|contentinfo|dialog)\\b[^>]*>`,
  'gi');

// Index just past the element's matching close tag; `from` (drop only the
// opening tag) when it is self-closed or never closed.
function elementEnd(html, tag, openTag, from) {
  if (openTag.endsWith('/>')) return from;
  if (RAW_TEXT_TAGS.has(tag)) {
    const closeRe = new RegExp(`</${tag}(?![\\w-])`, 'gi');
    closeRe.lastIndex = from;
    const c = closeRe.exec(html);
    if (!c) return from;
    const gt = html.indexOf('>', c.index);
    return gt === -1 ? html.length : gt + 1;
  }
  const re = new RegExp(`<(/?)${tag}(?![\\w-])[^>]*>`, 'gi');
  re.lastIndex = from;
  let depth = 1, m;
  while ((m = re.exec(html))) {
    if (!m[1] && m[0].endsWith('/>')) continue;
    depth += m[1] ? -1 : 1;
    if (depth === 0) return m.index + m[0].length;
  }
  return from;
}

function stripChrome(html) {
  const re = new RegExp(CHROME_OPEN_RE.source, 'gi');
  let out = '', pos = 0, m;
  while ((m = re.exec(html))) {
    const tag = (m[1] || m[2]).toLowerCase();
    out += html.slice(pos, m.index);
    pos = elementEnd(html, tag, m[0], m.index + m[0].length);
    re.lastIndex = pos;
  }
  return out + html.slice(pos);
}

// Site menus not marked up as navigation (#19). A mega-menu built from plain
// <div>/<section>/<ul> blocks (link cards, "Key Links" columns) escapes the
// tag and role checks above. Such a block is many real links with little text
// between them: at least MENU_MIN_LINKS links (same-page "#" and javascript:
// links don't count) and at most MENU_MAX_CHARS_PER_LINK visible characters
// per link. Only blocks that END BEFORE the page's title (its first <h1> with
// text of its own, so a logo link in an <h1> is not the title) are dropped:
// a block that holds the title, or a link list inside or after the article,
// is never touched, and a page with no title heading is left as it is.
// Mirrored by _DROP_LINK_MENUS_JS in _athena_fetch_page.py.
const MENU_MIN_LINKS = 10;
const MENU_MAX_CHARS_PER_LINK = 60;
const VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
  'link', 'meta', 'param', 'source', 'track', 'wbr']);
const MENU_RAW_TAGS = new Set(['script', 'style', 'noscript', 'textarea', 'title']);

// Index of the title heading's opening tag, or -1.
function titleIndex(html) {
  const openRe = /<h1(?![\w-])[^>]*>/gi;
  const closeRe = /<\/h1\s*>/gi;
  let m;
  while ((m = openRe.exec(html))) {
    closeRe.lastIndex = openRe.lastIndex;
    const c = closeRe.exec(html);
    if (!c) return -1;
    const own = replaceElements(html.slice(openRe.lastIndex, c.index), A_OPEN_RE, () => '');
    if (decodeEntities(stripTags(own)).trim()) return m.index;
    openRe.lastIndex = c.index + c[0].length;
  }
  return -1;
}

function stripLinkMenus(html) {
  const title = titleIndex(html);
  if (title <= 0) return html;
  const tagRe = /<(\/?)([a-zA-Z][\w-]*)([^>]*)>/g;
  const top = { text: 0, links: 0 };
  const stack = [];
  const drop = [];  // [start, end) of the outermost menu blocks, in order
  let last = 0, m;
  // Only elements that close before the title can be menus: stop there.
  while ((m = tagRe.exec(html)) && m.index < title) {
    const n = html.slice(last, m.index).replace(/\s+/g, ' ').trim().length;
    (stack.length ? stack[stack.length - 1] : top).text += n;
    last = tagRe.lastIndex;
    const tag = m[2].toLowerCase();
    if (!m[1]) {
      if (MENU_RAW_TAGS.has(tag)) {
        const closeRe = new RegExp(`</${tag}(?![\\w-])[^>]*>`, 'gi');
        closeRe.lastIndex = last;
        const c = closeRe.exec(html);
        if (!c) break;
        tagRe.lastIndex = last = c.index + c[0].length;
        continue;
      }
      if (VOID_TAGS.has(tag) || m[3].endsWith('/')) continue;
      let links = 0;
      if (tag === 'a') {
        const href = /(?:^|\s)href\s*=\s*["']?([^"'\s>]*)/i.exec(m[3]);
        if (href && href[1] && !/^(#|javascript:)/i.test(href[1])) links = 1;
      }
      stack.push({ tag, start: m.index, text: 0, links });
      continue;
    }
    let k = stack.length - 1;
    while (k >= 0 && stack[k].tag !== tag) k--;
    if (k < 0) continue;  // stray close tag
    const end = m.index + m[0].length;
    while (stack.length > k) {  // elements left open close here too
      const el = stack.pop();
      const parent = stack.length ? stack[stack.length - 1] : top;
      parent.text += el.text;
      parent.links += el.links;
      if (el.links >= MENU_MIN_LINKS && el.text <= MENU_MAX_CHARS_PER_LINK * el.links) {
        while (drop.length && drop[drop.length - 1][0] >= el.start) drop.pop();
        drop.push([el.start, end]);
      }
    }
  }
  if (!drop.length) return html;
  let out = '', pos = 0;
  for (const [s, e] of drop) { out += html.slice(pos, s); pos = e; }
  return out + html.slice(pos);
}

function visibleLength(html) {
  const t = decodeEntities(stripTags(stripChrome(stripLinkMenus(stripComments(html)))));
  return t.replace(/\s+/g, ' ').trim().length;
}

// Inner HTML of the first <tag> element, matched to its own closing tag
// (nested elements of the same name are counted, not taken as its end).
function elementInner(html, tag) {
  const open = new RegExp(`<${tag}(?![\\w-])[^>]*>`, 'i');
  const first = open.exec(html);
  if (!first) return null;
  const re = new RegExp(`<(/?)${tag}(?![\\w-])[^>]*>`, 'gi');
  re.lastIndex = first.index + first[0].length;
  let depth = 1, m;
  while ((m = re.exec(html))) {
    depth += m[1] ? -1 : 1;
    if (depth === 0) return { index: first.index, inner: html.slice(first.index + first[0].length, m.index) };
  }
  return { index: first.index, inner: html.slice(first.index + first[0].length) };
}

function pickContentRoot(html) {
  // The first <body> up to the last </body> (one forward pass for each).
  let body = html;
  const open = /<body(?![\w-])[^>]*>/i.exec(html);
  if (open) {
    let last = null;
    for (const c of html.matchAll(/<\/body\s*>/gi)) last = c;
    const from = open.index + open[0].length;
    if (last && last.index >= from) body = html.slice(from, last.index);
  }
  const candidates = ['article', 'main'].map(t => elementInner(html, t)).filter(Boolean);
  if (!candidates.length) return body;
  const root = candidates.sort((a, b) => a.index - b.index)[0].inner;
  const bodyLen = visibleLength(body);
  if (bodyLen >= THIN_ROOT_MIN_BODY && visibleLength(root) < THIN_ROOT_RATIO * bodyLen) return body;
  return root;
}

// ── Embedded videos (#29) ───────────────────────────────────────────────────
//
// A video played by a JS player, a <video> element or a video site's iframe is
// kept at its place: "[Video: <title>](<url>)", then its caption as an italic
// line, and one entry in document order in the videos list (--videos writes it
// to stderr as "ARCUS_VIDEOS <json>"). Nothing is fetched. Sources:
//   - <video src> / <video><source src type>: kind from the type or extension;
//   - <mux-player> / <mux-video playback-id>: Mux HLS stream and thumbnail;
//   - YouTube / Vimeo / Loom iframes: kind "embed", the canonical watch URL;
//   - Mux playback ids in the page's embedded data (Sanity "videoEmbed" blocks
//     and the like), for players that render nothing until scrolled into view
//     (an empty <mux-player> placeholder) or not at all in the server HTML.
//     Such a video goes where its player placeholder or its figure (matched by
//     caption) is, or else after the paragraph that precedes its block.
// Each video is held as a placeholder token until the end, like code.
const VIDEO_OPEN = String.fromCharCode(0xE002);
const VIDEO_CLOSE = String.fromCharCode(0xE003);
const VIDEO_REF_RE = new RegExp(`${VIDEO_OPEN}(\\d+)${VIDEO_CLOSE}`, 'g');
const VIDEO_TOKEN_TEST_RE = new RegExp(`${VIDEO_OPEN}\\d+${VIDEO_CLOSE}`);
const MUX_ID_RE = /^[A-Za-z0-9]+$/;
const DATA_VIDEO_MAX = 50;  // playback ids looked at per page (each costs a local scan)
const VIDEO_MAX = 200;  // videos kept per page; any further video element is dropped, as before #29

function muxVideo(id) {
  return { url: `https://stream.mux.com/${id}.m3u8`, kind: 'hls', poster: `https://image.mux.com/${id}/thumbnail.jpg` };
}

function fileKind(url, type) {
  const t = (type || '').toLowerCase();
  const path = url.split(/[?#]/)[0].toLowerCase();
  if (t.includes('mpegurl') || path.endsWith('.m3u8')) return 'hls';
  if (t.includes('webm') || path.endsWith('.webm')) return 'webm';
  return 'mp4';
}

function oneLine(s) { return (s || '').replace(/\s+/g, ' ').trim(); }

// A video or audio site's player iframe → its canonical URL (or null). Video
// (#29, #32): YouTube, Vimeo, Loom, Wistia, Dailymotion, Twitch, TikTok. Audio
// (#32): Spotify, Apple Podcasts, SoundCloud. Each id is checked against what
// the site uses, so nothing else of the iframe URL reaches the note.
function iframeMedia(src) {
  let m;
  const video = (url, poster = null) => ({ url, kind: 'embed', poster, media: 'video' });
  const audio = (url) => ({ url, kind: 'embed', poster: null, media: 'audio' });
  if ((m = /^https:\/\/(?:www\.)?youtube(?:-nocookie)?\.com\/embed\/([A-Za-z0-9_-]{6,20})(?:[?#]|$)/i.exec(src))) {
    return video(`https://www.youtube.com/watch?v=${m[1]}`, `https://i.ytimg.com/vi/${m[1]}/hqdefault.jpg`);
  }
  if ((m = /^https:\/\/player\.vimeo\.com\/video\/(\d{1,15})(?:[?#/]|$)/i.exec(src))) {
    return video(`https://vimeo.com/${m[1]}`);
  }
  if ((m = /^https:\/\/(?:www\.)?loom\.com\/embed\/([0-9a-f]{16,64})(?:[?#]|$)/i.exec(src))) {
    return video(`https://www.loom.com/share/${m[1]}`);
  }
  if ((m = /^https:\/\/fast\.wistia\.(?:net|com)\/embed\/(?:iframe|medias)\/([a-z0-9]{6,32})(?:[?#/]|$)/i.exec(src))) {
    return video(`https://fast.wistia.net/embed/iframe/${m[1]}`);
  }
  if ((m = /^https:\/\/www\.tiktok\.com\/(?:embed\/v2|embed|player\/v1)\/(\d{8,25})(?:[?#/]|$)/i.exec(src))) {
    return video(`https://www.tiktok.com/embed/v2/${m[1]}`);
  }
  if ((m = /^https:\/\/open\.spotify\.com\/(?:embed|embed-podcast)\/(track|episode|show|album|playlist|artist)\/([A-Za-z0-9]{10,40})(?:[?#/]|$)/i.exec(src))) {
    return audio(`https://open.spotify.com/${m[1].toLowerCase()}/${m[2]}`);
  }
  if ((m = /^https:\/\/open\.spotify\.com\/embed\/?\?(?:[^#]*&)?uri=spotify(?::|%3A)(track|episode|show|album|playlist|artist)(?::|%3A)([A-Za-z0-9]{10,40})(?:[&#]|$)/i.exec(src))) {
    return audio(`https://open.spotify.com/${m[1].toLowerCase()}/${m[2]}`);
  }
  let u;
  try { u = new URL(src); } catch { return null; }
  if (u.protocol !== 'https:') return null;
  const q = (k) => u.searchParams.get(k);
  const host = u.hostname.toLowerCase();
  const dmId = (s) => (s && /^[a-z0-9]{5,12}$/i.test(s) ? s : null);
  let id;
  if (/^(?:www\.)?dailymotion\.com$/.test(host) && (m = /^\/embed\/video\/([a-z0-9]{5,12})\/?$/i.exec(u.pathname))) id = m[1];
  else if (host === 'geo.dailymotion.com' && /^\/player(?:\/[\w-]+\.html)?$/.test(u.pathname)) id = dmId(q('video'));
  if (id) return video(`https://www.dailymotion.com/video/${id}`, `https://www.dailymotion.com/thumbnail/video/${id}`);
  if (host === 'player.twitch.tv') {
    if ((m = /^v?(\d{1,15})$/.exec(q('video') || ''))) return video(`https://www.twitch.tv/videos/${m[1]}`);
    if (/^[A-Za-z0-9_]{1,25}$/.test(q('channel') || '')) return video(`https://www.twitch.tv/${q('channel')}`);
    return null;
  }
  if (host === 'clips.twitch.tv' && u.pathname === '/embed' && /^[A-Za-z0-9_-]{1,100}$/.test(q('clip') || '')) {
    return video(`https://clips.twitch.tv/${q('clip')}`);
  }
  if (host === 'embed.podcasts.apple.com'
    && (m = /^\/([a-z]{2})\/podcast\/(?:([^/]{1,200})\/)?id(\d{1,15})\/?$/i.exec(u.pathname))) {
    const ep = /^\d{1,20}$/.test(q('i') || '') ? `?i=${q('i')}` : '';
    // The show's slug only when it is plain (it is optional in the URL).
    const slug = m[2] && /^[A-Za-z0-9._-]+$/.test(m[2]) ? m[2] + '/' : '';
    return audio(`https://podcasts.apple.com/${m[1].toLowerCase()}/podcast/${slug}id${m[3]}${ep}`);
  }
  if (host === 'w.soundcloud.com' && /^\/player\/?$/.test(u.pathname)
    && (m = /^https:\/\/((?:api\.)?soundcloud\.com\/[A-Za-z0-9_\/-]{1,300})(?:[?#]|$)/.exec(q('url') || ''))) {
    // An API URL (SoundCloud's own embed code) is no page to open: the
    // player, reduced to that one parameter, is.
    if (m[1].startsWith('api.')) return audio(`https://w.soundcloud.com/player/?url=${encodeURIComponent('https://' + m[1])}`);
    return audio(`https://${m[1]}`);
  }
  return null;
}

// An audio file's kind, from its type or extension (#32).
function audioKind(url, type) {
  const t = (type || '').toLowerCase().split(';')[0].trim();
  const byType = { 'audio/mpeg': 'mp3', 'audio/mp3': 'mp3', 'audio/ogg': 'ogg', 'audio/mp4': 'm4a', 'audio/x-m4a': 'm4a',
    'audio/aac': 'aac', 'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/wave': 'wav', 'audio/flac': 'flac',
    'audio/x-flac': 'flac', 'audio/opus': 'opus', 'audio/webm': 'webm' };
  if (byType[t]) return byType[t];
  const ext = (/\.([a-z0-9]{2,5})$/i.exec(url.split(/[?#]/)[0]) || [])[1];
  const e = (ext || '').toLowerCase();
  if (['mp3', 'm4a', 'aac', 'ogg', 'opus', 'wav', 'flac', 'webm'].includes(e)) return e;
  if (e === 'oga') return 'ogg';
  return 'audio';
}

function httpUrl(src, baseUrl) {
  if (!src) return null;
  const u = resolveUrl(src.trim(), baseUrl);
  return /^https?:\/\/[^\s/?#]/i.test(u) ? u : null;
}

// One video element (balanced markup, attributes rebuilt) → a video, a slot
// (a Mux player with no id yet: filled from the page data), or null.
function elementVideo(tag, attrs, inner, baseUrl) {
  const title = oneLine(attrValue(attrs, 'metadata-video-title') || attrValue(attrs, 'title')
    || attrValue(attrs, 'aria-label') || '');
  if (tag === 'mux-player' || tag === 'mux-video') {
    const raw = attrValue(attrs, 'playback-id') ?? attrValue(attrs, 'playbackid');
    if (raw === null || !raw.trim()) return { slot: true, title, caption: '' };
    const id = raw.split('?')[0].trim();
    if (!MUX_ID_RE.test(id)) return null;
    const v = muxVideo(id);
    const poster = httpUrl(attrValue(attrs, 'poster'), baseUrl);
    return { ...v, poster: poster || v.poster, title, caption: '' };
  }
  if (tag === 'iframe') {
    const src = httpUrl(attrValue(attrs, 'src') || attrValue(attrs, 'data-src'), baseUrl);
    const v = src ? iframeMedia(src) : null;
    return v ? { ...v, title, caption: '' } : null;
  }
  // <video> / <audio> (#32)
  let url = httpUrl(attrValue(attrs, 'src'), baseUrl), type = attrValue(attrs, 'type');
  if (!url) {
    for (const s of inner.matchAll(/<source(?![\w-])[^>]*>/gi)) {
      const u = httpUrl(attrValue(s[0], 'src'), baseUrl);
      if (u) { url = u; type = attrValue(s[0], 'type'); break; }
    }
  }
  if (!url) return null;
  if (tag === 'audio') return { url, kind: audioKind(url, type), poster: null, media: 'audio', title, caption: '' };
  return { url, kind: fileKind(url, type), poster: httpUrl(attrValue(attrs, 'poster'), baseUrl), title, caption: '' };
}

const VIDEO_OPEN_RE = /<(video|audio|mux-player|mux-video|iframe)(?![\w-])([^>]*?)(\s\/)?>/gi;

// Replace each video element in html by a token (pushed to vids); a video
// iframe of an unknown site is left for stripChrome; other unusable ones go.
function tokenizeVideoElements(html, baseUrl, vids, found) {
  return replaceElements(html, VIDEO_OPEN_RE, (whole, open, inner) => {
    const tag = open[1].toLowerCase(), attrs = open[2];
    const v = vids.length < VIDEO_MAX ? elementVideo(tag, attrs, inner || '', baseUrl) : null;
    if (!v) return tag === 'iframe' ? whole : '';
    vids.push(v);
    found.push(v);
    return `\n\n${VIDEO_OPEN}${vids.length - 1}${VIDEO_CLOSE}\n\n`;
  }, { optional: true });
}

// Figure caption text, without parts hidden from screen readers ("FIG. 01").
function captionText(html) {
  const shown = replaceElements(html, /<([a-z][\w-]*)(?![\w-])[^>]*\saria-hidden="true"[^>]*>/gi, () => '');
  return oneLine(decodeEntities(stripTags(shown)));
}

function norm(s) { return (s || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ''); }

function takeDataByCaption(data, caption) {
  const c = norm(caption);
  if (!c) return null;
  const d = data.find((x) => !x.used && norm(x.caption) && c.includes(norm(x.caption)));
  if (d) d.used = true;
  return d || null;
}

function markVideos(html, baseUrl, vids, data) {
  html = replaceElements(html, /<(figure)(?![\w-])[^>]*>/gi, (whole, _open, inner) => {
    let cap = null;
    replaceElements(inner, FIGCAPTION_OPEN_RE, (w, _o, c) => { cap = c; return w; }, { once: true });
    const caption = cap !== null ? captionText(cap) : '';
    const found = [];
    let body = tokenizeVideoElements(inner, baseUrl, vids, found);
    if (!found.length) {
      // A video box the player hasn't filled: matched to the page data by caption.
      const d = vids.length < VIDEO_MAX ? takeDataByCaption(data, caption) : null;
      if (!d) return whole;
      vids.push({ ...d });
      return `\n\n${VIDEO_OPEN}${vids.length - 1}${VIDEO_CLOSE}\n\n`;
    }
    const first = found[0];
    if (first.slot) {
      const d = takeDataByCaption(data, caption);
      if (d) Object.assign(first, d, { slot: false });
    }
    if (caption && !first.caption) first.caption = caption;
    return cap !== null ? replaceElements(body, FIGCAPTION_OPEN_RE, () => '', { once: true }) : body;
  });
  return tokenizeVideoElements(html, baseUrl, vids, []);
}

// ── page data: Mux playback ids in <script> JSON ─────────────────────────

// Index of the innermost "{" or "[" still open before i (JSON strings skipped,
// scanning backwards from a point outside any string), or -1.
function containerStart(s, i) {
  let depth = 0, inStr = false;
  for (let p = i - 1; p >= 0; p--) {
    const c = s[p];
    if (c === '"') {
      let b = 0;
      for (let q = p - 1; q >= 0 && s[q] === '\\'; q--) b++;
      if (b % 2 === 0) inStr = !inStr;
      continue;
    }
    if (inStr) continue;
    if (c === '}' || c === ']') depth++;
    else if (c === '{' || c === '[') { if (depth === 0) return p; depth--; }
  }
  return -1;
}

// The JSON value starting at s[i] ("{" or "["), parsed, with its end; or null.
function jsonAt(s, i) {
  let depth = 0, inStr = false;
  for (let p = i; p < s.length; p++) {
    const c = s[p];
    if (inStr) { if (c === '\\') p++; else if (c === '"') inStr = false; continue; }
    if (c === '"') inStr = true;
    else if (c === '{' || c === '[') depth++;
    else if (c === '}' || c === ']') {
      if (--depth === 0) {
        try { return { value: JSON.parse(s.slice(i, p + 1)), end: p + 1 }; } catch { return null; }
      }
    }
  }
  return null;
}

function blockText(b) {
  if (!b || typeof b !== 'object' || !Array.isArray(b.children)) return '';
  return oneLine(b.children.map((c) => (c && typeof c.text === 'string' ? c.text : '')).join(''));
}

function isMux(v) { return v && typeof v === 'object' && !Array.isArray(v) && typeof v.playbackId === 'string'; }

function collectDataVideos(html) {
  const out = [], seen = new Set();
  let budget = DATA_VIDEO_MAX;
  // Script bodies by a forward indexOf scan (linear, #22): "<script", its ">",
  // then the next "</script".
  const lower = html.toLowerCase();
  for (let i = lower.indexOf('<script'); i !== -1; ) {
    const gt = lower.indexOf('>', i);
    if (gt === -1) break;
    const close = lower.indexOf('</script', gt);
    if (close === -1) break;
    const next = lower.indexOf('<script', close);
    const named = /[\w-]/.test(lower[i + 7] || '');  // <scripts>, <script-x>: not a script
    let s = named ? '' : html.slice(gt + 1, close);
    i = next;
    if (!s.includes('playbackId')) continue;
    // JSON inside a JS string literal (one level of escaping): unescape once.
    if (s.includes('\\"playbackId\\"')) s = s.replace(/\\(["\\/])/g, '$1');
    for (const k of s.matchAll(/"playbackId"\s*:\s*"/g)) {
      if (budget-- <= 0) return out;
      const muxStart = containerStart(s, k.index);
      if (muxStart < 0 || s[muxStart] !== '{') continue;
      const parentStart = containerStart(s, muxStart);
      let blockStart = muxStart, block = null;
      if (parentStart >= 0 && s[parentStart] === '{') {
        const p = jsonAt(s, parentStart);
        if (p && typeof p.value._type === 'string') { blockStart = parentStart; block = p.value; }
      }
      if (seen.has(blockStart)) continue;
      seen.add(blockStart);
      let mux;
      if (block) {
        const props = Object.entries(block).filter(([, v]) => isMux(v));
        mux = (props.find(([key]) => !/mobile/i.test(key)) || props[0] || [])[1];
      } else {
        const m = jsonAt(s, muxStart);
        mux = m && isMux(m.value) ? m.value : null;
      }
      if (!mux || !MUX_ID_RE.test(mux.playbackId)) continue;
      // The block before it (portable text): its text says where the video goes.
      let q = blockStart - 1;
      while (q >= 0 && /\s/.test(s[q])) q--;
      let after = '';
      if (s[q] === ',') {
        q--;
        while (q >= 0 && /\s/.test(s[q])) q--;
        if (s[q] === '}') {
          const prevStart = containerStart(s, q);
          const prev = prevStart >= 0 ? jsonAt(s, prevStart) : null;
          if (prev) after = blockText(prev.value);
        }
      }
      const src = block || mux;
      out.push({
        ...muxVideo(mux.playbackId),
        title: oneLine(typeof mux.title === 'string' ? mux.title : (typeof src.title === 'string' ? src.title : '')),
        caption: oneLine(typeof src.caption === 'string' ? src.caption : ''),
        after,
      });
    }
  }
  return out;
}

// ── placement: tokens → markdown lines, and the videos list ──────────────

function videoMarkdown(v) {
  const kind = v.media === 'audio' ? 'Audio' : 'Video';
  const label = v.title ? `${kind}: ${escapeText(v.title)}` : kind;
  const line = `[${label}](${markdownUrl(v.url)})`;
  return v.caption ? `${line}\n\n*${escapeText(v.caption).replace(/[*_]/g, '\\$&')}*` : line;
}

// The videos list and each token's lines, in one pass over the paragraphs
// (linear, #22): a video's placement hint is the last paragraph before it.
function placeVideos(text, vids, data, list, audio = []) {
  // Id-less players left: the page data's videos not placed yet, in order,
  // when there are exactly as many.
  const slots = vids.filter((v) => v.slot);
  const left = data.filter((d) => !d.used);
  if (slots.length && slots.length === left.length) {
    slots.forEach((v, k) => { Object.assign(v, left[k], { slot: false, caption: left[k].caption || v.caption }); left[k].used = true; });
  }
  // The rest of the page data: after the paragraph before its block, else at the end.
  let paras = text.split('\n\n');
  let from = 0;
  for (const d of data.filter((x) => !x.used)) {
    vids.push({ ...d });
    const tok = `${VIDEO_OPEN}${vids.length - 1}${VIDEO_CLOSE}`;
    const tail = norm(d.after).slice(-80);
    let at = -1;
    if (tail) for (let i = from; i < paras.length; i++) if (norm(paras[i]).includes(tail)) { at = i; break; }
    if (at === -1) { paras.push(tok); from = paras.length; } else { paras.splice(at + 1, 0, tok); from = at + 2; }
  }
  const seenUrls = new Set();
  let last = '';
  paras = paras.map((p) => {
    if (!VIDEO_TOKEN_TEST_RE.test(p)) {
      if (p.trim()) last = p.trim();
      return p;
    }
    return p.replace(VIDEO_REF_RE, (_, k) => {
      const v = vids[Number(k)];
      if (!v || v.slot || !markdownUrl(v.url) || seenUrls.has(v.url)) return '';
      seenUrls.add(v.url);
      const md = videoMarkdown(v);
      // n: the place among all media, so the fallback can merge both lists.
      (v.media === 'audio' ? audio : list).push({ url: v.url, kind: v.kind, poster: v.poster ?? null,
        title: v.title || '', caption: v.caption || '', md, after: last.slice(-200), n: list.length + audio.length });
      return md;
    });
  });
  return paras.join('\n\n');
}

function htmlToMarkdown(html, baseUrl, videos = [], audio = []) {
  // A page can't forge a placeholder: arcus's marks are taken out here, and
  // decodeEntities never makes one. Embedded videos (#29): the page data is
  // read before anything (scripts included) is stripped.
  html = html.replace(MARK_RE, '');
  const data = collectDataVideos(html);
  const vids = [];

  // Linear time (#22): every rule below sees balanced, canonical markup.
  let text = pickContentRoot(balanceMarkup(html));

  // Remove HTML comments, then unmarked site menus (see stripLinkMenus; before
  // stripChrome, so a title heading inside chrome still marks where the
  // content starts), then videos (before stripChrome drops iframes), then page
  // chrome (see stripChrome).
  text = stripComments(text);
  text = stripLinkMenus(text);
  text = markVideos(text, baseUrl, vids, data);
  text = stripChrome(text);

  // Page text stays text (#23): escapeMarkup decodes each text node once and
  // escapes it for markdown, rewrites every tag with clean double-quoted
  // attributes, and turns <pre>/<code> into finished markdown held aside
  // until the end. Nothing below ever decodes entities again.
  const code = [];
  text = escapeMarkup(text, code);

  // Every converter matches only its own element (#20): each open tag ends at a
  // tag-name boundary, (?![\w-]), so <b> isn't <button>/<br>/<blockquote>,
  // <i> isn't <input>/<ins>, <em> isn't <embed>, <li> isn't <link> and <a>
  // isn't <area>/<abbr>; attributes are read by exact name (attrValue), so
  // data-href/data-src/data-alt aren't href/src/alt. A wrong match used to pair
  // with a later real close tag and flatten everything between the two.

  // Convert headings
  text = replaceElements(text, /<(h[1-6])(?![\w-])[^>]*>/gi,
    (_w, open, c) => `\n${HEADING_MARK}${'#'.repeat(Number(open[1][1]))} ${stripTags(c).trim()}\n`);

  // Convert links. Only http(s) targets (after resolving a relative href
  // against the page) become links; any other scheme (javascript:, file:,
  // obsidian:, data:, mailto:, ...) and same-page "#" links keep their text.
  text = replaceElements(text, A_OPEN_RE, (_w, open, c) => {
    const href = attrValue(open[2], 'href');
    if (href === null) return c;  // not a link: keep its content
    if (VIDEO_TOKEN_TEST_RE.test(c)) return c;  // a video inside a link stays the video (#29)
    const label = stripTags(c).trim();
    if (!label) return '';
    if (href.startsWith('#')) return label;
    const target = markdownUrl(resolveUrl(href, baseUrl));
    return target ? `[${label}](${target})` : label;
  });

  // Images. Many sites lazy-load: the real URL sits in data-src /
  // data-lazy-src / data-original (or the first data-srcset entry) and src is
  // missing or a data: placeholder (an LQIP; the wiz.io article hit this). A
  // real src always wins; a lazy URL is used only when there is none.
  // Relative URLs are resolved against the page, as for links, and only
  // http(s) images are embedded. The alt text is page text: escaped.
  text = text.replace(/<img(?![\w-])[^>]*>/gi, (tag) => {
    let src = attrValue(tag, 'src');
    if (src === null || /^data:/i.test(src)) {
      let lazy = attrValue(tag, 'data-src') || attrValue(tag, 'data-lazy-src')
        || attrValue(tag, 'data-original');
      if (!lazy) {
        const srcset = attrValue(tag, 'data-srcset');
        lazy = srcset ? srcset.split(',')[0].trim().split(/\s+/)[0] : null;
      }
      if (lazy && !/^data:/i.test(lazy)) src = lazy;
    }
    const target = src ? markdownUrl(resolveUrl(src, baseUrl)) : null;
    if (!target) return '';
    const alt = escapeText(attrValue(tag, 'alt') ?? '').replace(/\s+/g, ' ').trim();
    return `![${alt}](${target})`;
  });

  // Convert bold and italic. Empty emphasis (<b></b>) leaves no markers.
  const emphasis = (marker) => (_w, _open, c) => {
    const inner = stripTags(c);
    return inner.trim() ? `${marker}${inner.trim()}${marker}` : inner;
  };
  text = replaceElements(text, /<(strong|b)(?![\w-])[^>]*>/gi, emphasis('**'));
  text = replaceElements(text, /<(em|i)(?![\w-])[^>]*>/gi, emphasis('*'));

  // Tables (#30): after the inline rules, so a cell keeps its links and
  // emphasis; before blocks, so a layout table's cells become blocks.
  text = convertTables(text, code).replace(HEADING_MARK_RE, '');
  // Lists keep their nesting and numbers (#31); before quotes, so a list in a
  // quote stays a list.
  const listCode = new Set();
  text = convertLists(text, code, listCode);

  // Convert blockquotes. A blank line before and after (#26): text right
  // after a quote line would otherwise be a lazy continuation and join it.
  text = replaceElements(text, /<(blockquote)(?![\w-])[^>]*>/gi, (_w, _open, c) => {
    return '\n\n' + stripTags(c).trim().split('\n').map(l => `> ${l.trim()}`).join('\n') + '\n\n';
  });

  // List indentation, kept through the quote rule's line trims, is spaces now.
  text = text.replace(INDENT_MARK_RE, ' ');

  // Convert paragraphs and divs to double newlines
  text = text.replace(/<\/p\s*>/gi, '\n\n');
  // A FAQ's question and answer, and a definition list's terms, are blocks too (#34).
  text = text.replace(/<\/(?:summary|details|dt|dd|dl)\s*>/gi, '\n\n');
  text = text.replace(/<br(?![\w-])[^>]*>/gi, '\n');
  text = text.replace(/<\/div\s*>/gi, '\n');

  // Convert horizontal rules
  text = text.replace(/<hr(?![\w-])[^>]*>/gi, '\n---\n');

  // Strip all remaining HTML tags (text holds no "<" of its own: escaped)
  text = stripTags(text);

  // No line of page text may open a fence (Dataview runs ```dataviewjs and
  // friends); generated code is still held aside here.
  text = neutralizeFences(text);

  // Text pieces were escaped one by one (#25): a ":" ending one and a ":"
  // starting the next meet only now (so do "<" and "%"). Empty code goes first, so none sits
  // between them; the code itself (still held aside) is not touched.
  text = text.replace(CODE_REF_RE, (m, k) => (code[Number(k)] ? m : ''));
  text = text.replace(/:(?=:)/g, ':\\').replace(LT_PERCENT_RE, '&lt;' + ZERO_WIDTH_SPACE);

  // Two inline codes side by side: their backticks would run together, and a
  // backtick in the second one end the first, the rest being read as text.
  text = text.replace(ADJACENT_CODE_RE, (m, a, b) =>
    (code[Number(a)] + code[Number(b)]).includes('\n') ? m : m + ZERO_WIDTH_SPACE);

  // Put the code back (see escapeMarkup).
  text = restoreCode(text, code, listCode);

  // Clean up whitespace
  text = text.replace(/\n{3,}/g, '\n\n');          // max 2 consecutive newlines
  // Trailing whitespace per line. JavaScript ends a line at U+2028 / U+2029 too:
  // the indentation of a list's code before one stays, or the code would end there.
  text = text.replace(/.+/g, (l, at) => (/[\u2028\u2029]/.test(text[at + l.length] || '') && !l.trim()
    ? l : trimEndOf(l, ' \t')));
  text = text.replace(/^[ \t]+/gm, (m) => m.replace(/\t/g, '  ')); // tabs to spaces
  text = text.trim();

  // Videos last (#29): each token becomes its finished lines, in document order.
  text = placeVideos(text, vids, data, videos, audio);
  // "\n" is the only line end written.
  return text.replace(/\n{3,}/g, '\n\n').trim().replace(/\r\n?/g, '\n');
}

// ── Linear time (#22) ───────────────────────────────────────────────────────
//
// The rules above are regexes that pair an open tag with its close. On markup
// with unclosed tags each attempt rescanned to the end of the page (quadratic;
// a 300 KB page of unclosed <nav> took 47 s), and a tag missing its ">" made
// [^>]* scans run on too. balanceMarkup rewrites the page once, in linear
// time, so every tag is rebuilt whole and every element is closed: a close tag
// with no open element is dropped, and elements left open are closed where
// their parent closes or at the end. Browser-rendered pages are balanced
// already, so their output doesn't change. Every later tag regex relies on its
// output's shape: each "<" starts a whole tag whose ">" comes before any other
// "<" (a "<" of text, raw text or an attribute is escaped, comments are gone),
// so a [^>]* scan ends inside its own tag and the scans stay linear.

const BALANCE_RAW_TAGS = new Set(['script', 'style', 'noscript', 'textarea', 'title', 'xmp',
  'iframe', 'noembed', 'noframes']);
const TAG_NAME_OK_RE = /^[a-z][a-z0-9:-]*$/;
const TAG_NAME_CHAR_RE = /^[a-z0-9:-]$/;

function balanceMarkup(html) {
  const n = html.length;
  const stack = [];
  const openCount = new Map();
  let out = '', i = 0;
  // A "<" whose name scan finds no valid name is text. That scan ends where
  // the next "<"s' scans end too (no space, "/" or ">" between), so a later
  // "<" at or before the last invalid character it saw (badAt) is text with
  // no scan of its own: a run of "<h1" with no ">" after it was quadratic.
  let badAt = -1;
  const pop = () => {
    const t = stack.pop();
    openCount.set(t, openCount.get(t) - 1);
    out += '</' + t + '>';
  };
  while (i < n) {
    const lt = html.indexOf('<', i);
    if (lt === -1) { out += html.slice(i); break; }
    out += html.slice(i, lt);
    if (html.startsWith('<!--', lt)) { const e = html.indexOf('-->', lt + 4); i = e === -1 ? n : e + 3; continue; }
    if (html[lt + 1] === '!' || html[lt + 1] === '?') { const e = html.indexOf('>', lt); i = e === -1 ? n : e + 1; continue; }
    if (!isTagStart(html, lt)) { out += '&lt;'; i = lt + 1; continue; }
    const ns = lt + (html[lt + 1] === '/' ? 2 : 1);
    if (ns <= badAt) { out += '&lt;'; i = lt + 1; continue; }
    TAG_NAME_RE.lastIndex = ns;
    const name = TAG_NAME_RE.exec(html)[0];
    if (!TAG_NAME_OK_RE.test(name.toLowerCase())) {  // not a tag: text
      badAt = ns + name.length - 1;
      while (badAt > ns && TAG_NAME_CHAR_RE.test(html[badAt].toLowerCase())) badAt--;
      out += '&lt;'; i = lt + 1; continue;
    }
    const t = readTag(html, lt);
    i = t.end;
    if (t.close) {
      if (openCount.get(t.name) > 0) {
        while (stack[stack.length - 1] !== t.name) pop();  // close what was left open inside
        pop();
      }
      continue;  // a close tag with no open element is dropped
    }
    let attrs = '';
    for (const [k, v] of t.attrs) {
      if (CLEAN_ATTR_NAME_RE.test(k)) attrs += ' ' + k + '="' + escapeAttr(decodeEntities(v)) + '"';
    }
    if (BALANCE_RAW_TAGS.has(t.name) && !t.selfClose) {
      // Raw text up to its own close; only then look for that close's ">".
      const closeRe = new RegExp('</' + t.name + '(?![\\w-])', 'gi');
      closeRe.lastIndex = i;
      const c = closeRe.exec(html);
      const stop = c ? c.index : n;
      // Its content is text: a "<" in it is written "&lt;" so no later rule
      // reads a tag there (decoded once later, the text is unchanged).
      out += '<' + t.name + attrs + '>' + html.slice(i, stop).replace(/</g, '&lt;') + '</' + t.name + '>';
      if (!c) { i = n; continue; }
      const gt = html.indexOf('>', c.index);
      i = gt === -1 ? n : gt + 1;
      continue;
    }
    out += '<' + t.name + attrs + (t.selfClose ? ' /' : '') + '>';
    if (!t.selfClose && !VOID_TAGS.has(t.name)) {
      stack.push(t.name);
      openCount.set(t.name, (openCount.get(t.name) || 0) + 1);
    }
  }
  while (stack.length) pop();
  return out;
}

// ── Page text → markdown text (#23) ─────────────────────────────────────────
//
// Page text must never become markup in the note: a page that shows
// "&lt;img src=...&gt;" or "![x](url)" as text, or hides a tag in an attribute,
// must not produce a live tag, link, embed or wikilink that Obsidian renders
// (and fetches) when the note is opened.

// The characters arcus holds places with: U+E000-E001 code, E002-E003 videos,
// E004 headings, E005-E006 lists (E007 was a mark until 0.13.3). None of them
// comes in with a page, written as itself or as an entity: a placeholder is
// replaced after the text around it was escaped, so a forged one could join
// what the escaping took apart. Other private-use characters (icon fonts) stay.
const MARK_RE = /[\uE000-\uE007]/g;
const isMark = (cp) => cp >= 0xE000 && cp <= 0xE007;

// Placeholders for code held aside until the end.
const CODE_OPEN = String.fromCharCode(0xE000);
const CODE_CLOSE = String.fromCharCode(0xE001);
const CODE_MARK_RE = new RegExp(`[${CODE_OPEN}${CODE_CLOSE}]`, 'g');
const CODE_REF_RE = new RegExp(`${CODE_OPEN}(\\d+)${CODE_CLOSE}`, 'g');
const ADJACENT_CODE_RE = new RegExp(`${CODE_OPEN}(\\d+)${CODE_CLOSE}(?=${CODE_OPEN}(\\d+)${CODE_CLOSE})`, 'g');

// ── Tables (#30) ────────────────────────────────────────────────────────────
//
// A data table becomes a GFM pipe table: the header is the first row (a thead
// or th row when the page has one), a cell's content is one line with its
// pipes escaped, and a colspan/rowspan leaves blank cells. A <caption> and any
// stray text are paragraphs before it. A layout table (fewer than two columns,
// no row with two cells of text, a table inside it, a code block or video in a cell, or wider than
// TABLE_MAX_COLS) becomes text blocks, one per cell, converted by the rules
// after this one. One linear scan over the canonical tags: <td>/<th>/<tr>
// close the open cell/row (server HTML leaves end tags implied, and
// balanceMarkup nests them instead), and tables nested deeper than
// TABLE_MAX_DEPTH are read as plain content, so nothing is copied more than
// TABLE_MAX_DEPTH times.
const TABLE_TAG_RE = /<(\/?)(table|caption|thead|tr|td|th)(?![\w-])([^>]*)>/gi;
const TABLE_MAX_DEPTH = 8;
const TABLE_MAX_COLS = 100;
const TABLE_MAX_SPAN = 64;
const CELL_BREAK_RE = /<\/?(?:br|p|div|li|ul|ol|dl|dt|dd|h[1-6]|blockquote|section|article|figure|figcaption|hr|tr|td|th|table|caption)(?![\w-])[^>]*>/gi;

function spanValue(attrs, name, max) {
  const v = attrValue(attrs, name);
  const n = v === null ? 1 : parseInt(v, 10);
  return Number.isFinite(n) && n >= 1 ? Math.min(n, max) : 1;
}

// Marks a heading the heading rule wrote, so a cell drops only those "#"s,
// never a "#" of page text ("# of users"). Removed right after the tables.
const HEADING_MARK = String.fromCharCode(0xE004);
const HEADING_MARK_RE = new RegExp(HEADING_MARK, 'g');
const CELL_HEADING_RE = new RegExp(`${HEADING_MARK}#{1,6}[ \\t]+`, 'g');

// ── Lists (#31) ─────────────────────────────────────────────────────────────
//
// One linear stack scan over <ul>/<ol>/<li>: a child list is indented under
// its parent item by the parent marker's width ("- " 2, "10. " 4), an <ol> is
// numbered (start, value and reversed honoured), and an <li> closes the open
// item of its list (server HTML leaves </li> out). Indentation is written as
// INDENT_MARK, so the line trims after this (blockquotes) keep it; it becomes
// spaces once they are done. Page text holds no INDENT_MARK (removed on input).
// Lists deeper than LIST_MAX_DEPTH continue at that depth.
const INDENT_MARK = String.fromCharCode(0xE005);
const INDENT_MARK_RE = new RegExp(INDENT_MARK, 'g');
// Starts a child list's text inside its parent item: no blank line before it.
const NEST_MARK = String.fromCharCode(0xE006);
const LIST_TAG_RE = /<(\/?)(ul|ol|li)(?![\w-])([^>]*)>/gi;
const LIST_MAX_DEPTH = 10;
const LIST_MAX_NUMBER = 999999999;   // CommonMark: at most nine digits
const ITEM_LINE_RE = /<br(?![\w-])[^>]*>/gi;
const ITEM_BLOCK_RE = /<\/?(?:p|div|h[1-6]|section|article|header|footer|figure|figcaption|blockquote|pre|dl|dt|dd|hr)(?![\w-])[^>]*>/gi;

function listNumber(attrs, name) {
  const v = attrValue(attrs, name);
  if (v === null || !/^\s*[+-]?\d+\s*$/.test(v)) return null;
  return Math.min(Math.max(parseInt(v, 10), 0), LIST_MAX_NUMBER);
}

const isBlockRef = (s, code) => {
  const m = /^\D(\d+)\D$/.exec(s);
  return Boolean(m && s[0] === CODE_OPEN && (code[Number(m[1])] || '').includes('\n'));
};

// An item's HTML -> its lines (trimmed; one blank line at most between blocks).
// A code block gets a line of its own, indented with the item when the code is
// put back (listCode); a child list follows its parent's text with no blank line.
function itemLines(html, code, listCode) {
  html = html.replace(CODE_REF_RE, (m, k) => {
    // A child list's code is placed already (listCode); inline code stays inline.
    if (listCode.has(Number(k)) || !(code[Number(k)] || '').includes('\n')) return m;
    listCode.add(Number(k));
    return '\n\n' + m + '\n\n';
  });
  const lines = stripTags(html.replace(ITEM_LINE_RE, '\n').replace(ITEM_BLOCK_RE, '\n\n'))
    .split('\n').map((l) => l.trim());
  const out = [];
  for (let l of lines) {
    if (l.startsWith(NEST_MARK)) {
      l = l.slice(1);
      while (out.length && !out[out.length - 1]) out.pop();
    }
    if (!l && (!out.length || !out[out.length - 1])) continue;
    out.push(l);
  }
  while (out.length && !out[out.length - 1]) out.pop();
  return out;
}

function renderList(l, code, listCode) {
  const lines = [];
  const lead = stripTags(l.lead).replace(/\s+/g, ' ').trim();
  if (lead) lines.push(lead, '');
  const step = l.reversed ? -1 : 1;
  let n = l.start !== null ? l.start : (l.reversed ? l.items.length : 1);
  for (const it of l.items) {
    if (it.value !== null) n = it.value;
    const marker = l.ordered ? Math.min(Math.max(n, 0), LIST_MAX_NUMBER) + '.' : '-';
    n += step;
    const body = itemLines(it.html, code, listCode);
    if (!body.length) continue;
    const pad = INDENT_MARK.repeat(marker.length + 1);
    const first = it.hasText && !isBlockRef(body[0], code) ? marker + ' ' + body.shift() : marker;
    lines.push(first, ...body.map((s) => (s ? pad + s : '')));
  }
  return lines.join('\n');
}

function convertLists(text, code, listCode) {
  if (!/<(?:ul|ol|li)(?![\w-])/i.test(text)) return text;
  const out = [];
  const stack = [];
  let pos = 0;
  const put = (s) => {
    const l = stack[stack.length - 1];
    if (!l) { out.push(s); return; }
    if (l.implicit && !l.item && s.trim()) {   // text after <li>s outside a list ends them
      close();
      put(s);
      return;
    }
    // Text between items (no <li> open) is a paragraph of the item before it.
    const it = l.item || (s.trim() && l.items[l.items.length - 1]);
    if (it) {
      if (!it.nested && stripTags(s).trim()) it.hasText = true;
      it.html += l.item ? s : '\n\n' + s;
    } else l.lead += s;
  };
  const newList = (ordered, attrs, implicit) => ({
    ordered, implicit, reversed: ordered && attrValue(attrs, 'reversed') !== null,
    start: ordered ? listNumber(attrs, 'start') : null, items: [], item: null, lead: '', over: 0,
  });
  const close = () => {
    const l = stack.pop();
    const md = renderList(l, code, listCode);
    const parent = stack[stack.length - 1];
    const it = parent && (parent.item || parent.items[parent.items.length - 1]);
    // A child list follows its parent's text directly, unless it couldn't
    // interrupt a paragraph there (CommonMark): an ordered list not starting at
    // 1, or an empty first item (a bare "-" would underline the text above).
    const first = md.slice(0, (md + '\n').indexOf('\n'));
    const blank = first === '-' || /^\d+\.$/.test(first) || (/^\d+\. /.test(first) && !first.startsWith('1. '));
    if (it) { if (md) { it.html += (blank ? '\n\n' : '\n' + NEST_MARK) + md + '\n\n'; it.nested += 1; } }
    else put('\n\n' + md + '\n\n');
  };
  LIST_TAG_RE.lastIndex = 0;
  let m;
  while ((m = LIST_TAG_RE.exec(text)) !== null) {
    const [tag, slash, rawName, attrs] = m;
    const name = rawName.toLowerCase();
    if (m.index > pos) put(text.slice(pos, m.index));
    pos = m.index + tag.length;
    const l = stack[stack.length - 1];
    if (name !== 'li') {
      if (!slash) {
        if (stack.length >= LIST_MAX_DEPTH) { l.over += 1; continue; }
        stack.push(newList(name === 'ol', attrs, false));
      } else if (l && l.over > 0) l.over -= 1;
      else if (l && !l.implicit) close();
      continue;
    }
    if (slash) {
      if (l) l.item = null;
      continue;
    }
    let cur = l;
    if (!cur) { cur = newList(false, '', true); stack.push(cur); }
    cur.item = { html: '', value: cur.ordered ? listNumber(attrs, 'value') : null, hasText: false, nested: 0 };
    cur.items.push(cur.item);
  }
  if (pos < text.length) put(text.slice(pos));
  while (stack.length) close();
  return out.join('');
}

// A cell's content as one table-safe line, or null when it can't be one (a
// code block or a video). Inline code holding a pipe is listed in `pipes`:
// it is escaped only once the table is known to be a GFM table.
function cellLine(html, code, pipes) {
  if (VIDEO_TOKEN_TEST_RE.test(html)) return null;
  let blockCode = false;
  html.replace(CODE_REF_RE, (_m, k) => {
    const c = code[Number(k)];
    if (c && c.includes('\n')) blockCode = true;
    else if (c && c.includes('|')) pipes.push(Number(k));
    return '';
  });
  if (blockCode) return null;
  return stripTags(html.replace(CELL_BREAK_RE, ' '))
    .replace(CELL_HEADING_RE, '')   // a heading inside a cell is its text
    .replace(/\s+/g, ' ').trim()
    .replace(/\|/g, '\\|');
}

function renderTable(t, code) {
  const before = [t.caption, t.stray].map((s) => stripTags(s.replace(CELL_BREAK_RE, ' ')).replace(/\s+/g, ' ').trim())
    .filter(Boolean);
  const layout = () => '\n\n' + before.join('\n\n') + '\n\n'
    + t.rows.flatMap((r) => r.cells.map((c) => c.html)).join('\n\n') + '\n\n';
  if (t.layout) return layout();
  // Grid: rowspan pending per column; spans leave blank cells.
  const rows = t.rows.filter((r) => r.cells.length);
  const grid = [];
  const pipes = [];
  let pending = [];
  for (let r = 0; r < rows.length; r++) {
    const line = [];
    for (let c = 0; c < pending.length; c++) {
      if (pending[c] > 0) line[c] = '';
    }
    let c = 0;
    for (const cell of rows[r].cells) {
      while (line[c] !== undefined) c++;
      const text = cellLine(cell.html, code, pipes);
      if (text === null) return layout();
      const cs = cell.colspan;
      if (c + cs > TABLE_MAX_COLS) return layout();
      const rs = Math.min(cell.rowspan, rows.length - r);
      for (let k = 0; k < cs; k++) {
        line[c + k] = k === 0 ? text : '';
        if (rs > 1) pending[c + k] = rs;   // decremented below, with this row
      }
      c += cs;
    }
    for (let k = 0; k < line.length; k++) if (line[k] === undefined) line[k] = '';
    for (let k = 0; k < pending.length; k++) if (pending[k] > 0) pending[k] -= 1;
    grid.push(line);
  }
  while (grid.length && !grid[grid.length - 1].some(Boolean)) grid.pop();
  let ncols = grid.reduce((n, l) => Math.max(n, l.length), 0);
  while (ncols > 0 && grid.every((l) => !l[ncols - 1])) ncols--;
  if (!grid.length || ncols === 0) return before.length ? '\n\n' + before.join('\n\n') + '\n\n' : '\n\n';
  // One column, or no row with two cells of text (an icon beside a notice): layout.
  if (ncols < 2 || !grid.some((l) => l.filter(Boolean).length > 1)) return layout();
  for (const k of pipes) code[k] = code[k].replace(/\|/g, '\\|');
  const row = (l) => '| ' + Array.from({ length: ncols }, (_, k) => l[k] || '').join(' | ') + ' |';
  const lines = [row(grid[0]), '| ' + Array(ncols).fill('---').join(' | ') + ' |', ...grid.slice(1).map(row)];
  return '\n\n' + [...before, lines.join('\n')].join('\n\n') + '\n\n';
}

function convertTables(text, code) {
  if (!/<table(?![\w-])/i.test(text)) return text;
  const out = [];
  const stack = [];
  let pos = 0;
  // Where text inside the innermost table goes: its open cell, its caption,
  // or its stray text.
  const sink = (s) => {
    const t = stack[stack.length - 1];
    if (t.cell) t.cell.html += s;
    else if (t.inCaption) t.caption += s;
    else t.stray += s;
  };
  const put = (s) => { if (stack.length) sink(s); else out.push(s); };
  const closeCell = (t) => { t.cell = null; };
  const closeRow = (t) => { closeCell(t); t.row = null; };
  TABLE_TAG_RE.lastIndex = 0;
  let m;
  while ((m = TABLE_TAG_RE.exec(text)) !== null) {
    const [tag, slash, rawName, attrs] = m;
    const name = rawName.toLowerCase();
    if (m.index > pos) put(text.slice(pos, m.index));
    pos = m.index + tag.length;
    const t = stack[stack.length - 1];
    if (name === 'table') {
      if (!slash) {
        if (stack.length >= TABLE_MAX_DEPTH) { t.layout = true; t.depth += 1; continue; }
        if (t) t.layout = true;
        stack.push({ rows: [], row: null, cell: null, caption: '', stray: '', inCaption: false,
          head: false, layout: false, depth: 0 });
      } else if (t && t.depth > 0) {
        t.depth -= 1;   // the end of a table read as content
      } else if (t) {
        stack.pop();
        put(renderTable(t, code));
      }
      continue;
    }
    if (!t) { out.push(tag); continue; }   // a table part outside any table
    if (name === 'caption') { closeRow(t); t.inCaption = !slash; continue; }
    if (name === 'thead') { closeRow(t); t.head = !slash; continue; }
    if (name === 'tr') {
      closeRow(t);
      if (!slash) { t.row = { cells: [] }; t.rows.push(t.row); }
      continue;
    }
    // td / th
    if (slash) { closeCell(t); continue; }
    t.inCaption = false;
    if (!t.row) { t.row = { cells: [] }; t.rows.push(t.row); }
    t.cell = { html: '', colspan: spanValue(attrs, 'colspan', TABLE_MAX_SPAN),
      rowspan: spanValue(attrs, 'rowspan', Number.MAX_SAFE_INTEGER) };
    t.row.cells.push(t.cell);
  }
  if (pos < text.length) put(text.slice(pos));
  while (stack.length) { const t = stack.pop(); put(renderTable(t, code)); }
  return out.join('');
}
const ENTITY_START_RE = /&(?=(?:#\d+|#x[0-9a-f]+|amp|lt|gt|quot|apos|nbsp);)/gi;
// RCDATA elements hold text, never markup; RAWTEXT ones are not page text.
const RCDATA_TAGS = new Set(['textarea', 'title']);
const RAWTEXT_TAGS = new Set(['script', 'style', 'noscript', 'xmp', 'iframe', 'noembed', 'noframes']);

// Decoded page text → markdown that shows exactly that text. Escapes "\" first
// (so no text backslash can escape the escapes), "`" (no code spans, so no
// Dataview inline queries, and no backtick fences), "&" where it would start an
// entity, "<" (no tags, autolinks, HTML blocks or Templater "<% %>"), and "[" /
// "]" (no links, embeds, reference links or [[wikilinks]]). "~" too: no tilde
// fence can form, even from pieces that only meet later (an empty <code>
// between them). ">" stays: without "<" it starts no markup (at most a quote
// at the start of a line). neutralizeFences is a second line of defence.
function escapeText(s) {
  return s.replace(CODE_MARK_RE, '')
    .replace(/\\/g, '\\\\')
    .replace(/`/g, '\\`').replace(/~/g, '\\~')
    .replace(ENTITY_START_RE, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/\[/g, '\\[').replace(/\]/g, '\\]')
    .replace(LT_PERCENT_RE, '&lt;' + ZERO_WIDTH_SPACE)
    .replace(/:(?=:)/g, ':\\');  // no Dataview inline field "k:: v" (#25); as athena's note_safety
}

function escapeAttr(s) {
  return s.replace(CODE_MARK_RE, '').replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// An http(s) URL, made safe inside a markdown link target, or null for any
// other scheme or a URL that stayed relative. Percent-encoded: whitespace,
// controls, parentheses and angle brackets (they end the target early), a
// backtick (it would pair with one of the text after it, turning the code
// there into text), a backslash that would escape what follows it, the
// closing ")" included, and the first of two "[" (a wikilink, if the link
// around it breaks). As markdown_url in _shared/markdown_text.py.
function markdownUrl(u) {
  if (!u || !/^https?:\/\/[^\s/?#]/i.test(u)) return null;
  return u.replace(/[\s\x00-\x1f\x7f()<>`]|\\(?=[!-/:-@[-`{-~\s\x00-\x1f\x7f]|$)|\[(?=\[)/g,
    (c) => '%' + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0'))
    .replace(/(?<=:):/g, '%3A');  // no "::" field separator (#25)
}

const TAG_NAME_RE = /[a-zA-Z][^\s\/>]*/y;
const ATTR_NAME_RE = /[^\s\/>][^\s\/>=]*/y;
const UNQUOTED_RE = /[^\s>]*/y;
const CLEAN_ATTR_NAME_RE = /^[a-z_:][a-z0-9_:.-]*$/;

// One tag at html[i] === '<' (the caller checked a name follows): its name,
// whether it closes, its attributes [[name, raw value]], and the index just
// past it. Quoted values may hold ">" and "<"; an unterminated tag or quote
// runs to the end of the input. Linear in the tag's length.
function readTag(html, i) {
  const n = html.length;
  let j = i + 1, close = false;
  if (html[j] === '/') { close = true; j++; }
  TAG_NAME_RE.lastIndex = j;
  const name = TAG_NAME_RE.exec(html)[0].toLowerCase();
  j = TAG_NAME_RE.lastIndex;
  const attrs = [];
  let selfClose = false;
  while (j < n) {
    while (j < n && (html[j] === '/' || /\s/.test(html[j]))) {
      if (html[j] === '/' && html[j + 1] === '>') selfClose = true;
      j++;
    }
    if (j >= n) break;
    if (html[j] === '>') { j++; return { name, close, attrs, selfClose, end: j }; }
    ATTR_NAME_RE.lastIndex = j;
    const an = ATTR_NAME_RE.exec(html)[0].toLowerCase();
    j = ATTR_NAME_RE.lastIndex;
    while (j < n && /\s/.test(html[j])) j++;
    let value = '';
    if (html[j] === '=') {
      j++;
      while (j < n && /\s/.test(html[j])) j++;
      const q = html[j];
      if (q === '"' || q === "'") {
        const e = html.indexOf(q, j + 1);
        value = html.slice(j + 1, e === -1 ? n : e);
        j = e === -1 ? n : e + 1;
      } else {
        UNQUOTED_RE.lastIndex = j;
        value = UNQUOTED_RE.exec(html)[0];
        j = UNQUOTED_RE.lastIndex;
      }
    }
    attrs.push([an, value]);
  }
  return { name, close, attrs, selfClose, end: n };
}

function isTagStart(html, i) {
  const c = html[i + 1] || '';
  return /[a-zA-Z]/.test(c) || (c === '/' && /[a-zA-Z]/.test(html[i + 2] || ''));
}

// The text of a <pre>/<code> element whose open tag ends at i, up to its
// matching close tag (same-name nesting counted): entities decoded once,
// <br> as a newline, other tags dropped. Returns [text, index past the close].
function readCodeText(html, i, tag) {
  const n = html.length;
  let out = '', depth = 1;
  while (i < n) {
    const lt = html.indexOf('<', i);
    if (lt === -1) { out += decodeEntities(html.slice(i)); i = n; break; }
    out += decodeEntities(html.slice(i, lt));
    if (html.startsWith('<!--', lt)) { const e = html.indexOf('-->', lt + 4); i = e === -1 ? n : e + 3; continue; }
    if (!isTagStart(html, lt)) { out += '<'; i = lt + 1; continue; }
    const t = readTag(html, lt);
    i = t.end;
    if (t.name === tag) {
      depth += t.close ? -1 : (t.selfClose ? 0 : 1);
      if (depth === 0) break;
    } else if (t.name === 'br' && !t.close) {
      out += '\n';
    }
  }
  // Templater runs "<% ... %>" anywhere in the raw file, code included, and
  // ignores markdown: the one sequence code can't keep literally. A zero-width
  // space splits it, as TEMPLATER in _shared/markdown_text.py.
  // Line ends are "\n" from here on: a lone "\r" (written as &#13;, say) ends a
  // line for whoever reads the note, but was no line end to the rules below.
  return [out.replace(CODE_MARK_RE, '').replace(/\r\n?/g, '\n').replace(/<(?=%)/g, '<' + ZERO_WIDTH_SPACE), i];
}

// A line that would open a fenced block: optional container prefixes (quote
// markers, list markers), then 3+ backticks or tildes. The run's first
// character is escaped so the line is text. Text backticks are escaped
// already; this catches tilde fences, which need the line start.
const FENCE_LINE_RE = /^((?:[ \t>]|[-*+][ \t]|\d{1,9}[.)][ \t])*)(`{3,}|~{3,})/gm;
function neutralizeFences(text) {
  return text.replace(FENCE_LINE_RE, (_, pre, run) => pre + '\\' + run);
}

// Inline code whose content starts with "=" or "$=" is a Dataview inline
// query (DQL or JavaScript) in Obsidian: a zero-width space in front keeps it
// plain code.
const INLINE_QUERY_RE = /^\s*\$?=/;
const ZERO_WIDTH_SPACE = String.fromCharCode(0x200B);
// "<%" in text: "&lt;", and the zero-width space as well (see TEMPLATER in
// _shared/markdown_text.py).
const LT_PERCENT_RE = /&lt;(?=\\*%)/g;

function longestBacktickRun(s) {
  let best = 0;
  for (const m of s.matchAll(/`+/g)) best = Math.max(best, m[0].length);
  return best;
}

// Inline code: one line (a line break inside could start a markdown block),
// fenced with more backticks than any run in the code.
function inlineCode(s) {
  let t = s.replace(/\s+/g, (w) => (w.includes('\n') ? ' ' : w));
  if (!t.trim()) return '';
  if (INLINE_QUERY_RE.test(t)) t = ZERO_WIDTH_SPACE + t;
  // Dataview reads "k:: v" inside inline code too (#25); code can't hold an
  // escape, so a zero-width space splits each "::".
  t = t.replace(/:(?=:)/g, ':' + ZERO_WIDTH_SPACE);
  const fence = '`'.repeat(longestBacktickRun(t) + 1);
  const pad = (t.startsWith('`') || t.endsWith('`')) ? ' ' : '';
  return fence + pad + t + pad + fence;
}

// A fenced block, its fence longer than any backtick run in the code. It is
// put back as a top-level block, with blank lines around it, so no container
// it lands in (list item, heading, quote, link text) can end early and leave
// code lines to be read as markdown.
function codeBlock(s) {
  const t = s.replace(/^\n+/, '').trimEnd();
  if (!t.trim()) return '';
  const fence = '`'.repeat(Math.max(3, longestBacktickRun(t) + 1));
  return `\n\n${fence}\n${t}\n${fence}\n\n`;
}

// A code block inside a list item (listCode, #31) is indented with the item:
// the spaces before it on its line.
function restoreCode(text, code, listCode = new Set()) {
  return text.replace(LIST_CODE_REF_RE, (_, pad = '', k) => {
    const c = code[Number(k)] ?? '';
    if (!pad || !listCode.has(Number(k))) return pad + c;
    // The item already has blank lines around it (itemLines).
    return trimEndOf(c.replace(/^\n+/, ''), '\n').split('\n').map((s) => (s ? pad + s : s)).join('\n');
  });
}
const LIST_CODE_REF_RE = new RegExp(`(^ *)?${CODE_OPEN}(\\d+)${CODE_CLOSE}`, 'gm');

// Rewrite html so the converters see only markup they can trust: each text
// node decoded once and escaped (escapeText); each tag rebuilt with clean,
// double-quoted, escaped attributes (a "<img ...>" inside a quoted attribute
// can no longer look like a tag); <pre>/<code> replaced by a placeholder for
// their finished markdown (pushed to code); RCDATA content (<textarea>,
// <title>) escaped as text; RAWTEXT content (<script>, <style>, ...) dropped.
// Linear: every scan moves forward.
function escapeMarkup(html, code) {
  const n = html.length;
  let out = '', i = 0;
  while (i < n) {
    const lt = html.indexOf('<', i);
    const end = lt === -1 ? n : lt;
    if (end > i) out += escapeText(decodeEntities(html.slice(i, end)));
    if (lt === -1) break;
    if (html.startsWith('<!--', lt)) { const e = html.indexOf('-->', lt + 4); i = e === -1 ? n : e + 3; continue; }
    if (html[lt + 1] === '!' || html[lt + 1] === '?') { const e = html.indexOf('>', lt); i = e === -1 ? n : e + 1; continue; }
    if (!isTagStart(html, lt)) { out += '&lt;'; i = lt + 1; continue; }
    const t = readTag(html, lt);
    i = t.end;
    if (t.close) { out += `</${t.name}>`; continue; }
    if (t.name === 'pre' || t.name === 'code') {
      if (t.selfClose) continue;
      const [body, next] = readCodeText(html, i, t.name);
      i = next;
      code.push(t.name === 'pre' ? codeBlock(body) : inlineCode(body));
      out += CODE_OPEN + (code.length - 1) + CODE_CLOSE;
      continue;
    }
    if (RCDATA_TAGS.has(t.name) || RAWTEXT_TAGS.has(t.name)) {
      const closeRe = new RegExp(`</${t.name}(?![\\w-])`, 'gi');
      closeRe.lastIndex = i;
      const c = t.selfClose ? null : closeRe.exec(html);
      const stop = t.selfClose ? i : (c ? c.index : n);
      if (RCDATA_TAGS.has(t.name)) out += `<${t.name}>${escapeText(decodeEntities(html.slice(i, stop)))}`;
      i = stop;  // the close tag is read on the next turn
      continue;
    }
    let attrs = '';
    for (const [k, v] of t.attrs) {
      if (CLEAN_ATTR_NAME_RE.test(k)) attrs += ` ${k}="${escapeAttr(decodeEntities(v))}"`;
    }
    out += `<${t.name}${attrs}${t.selfClose ? ' /' : ''}>`;
  }
  return out;
}

// Value of the attribute with exactly this name in a tag escapeMarkup rebuilt
// (or that tag's attribute text), decoded, or null: `src` is not read out of
// `data-src="…"`.
function attrValue(tag, name) {
  const m = new RegExp(`(?<![\\w-])${name}="([^"]*)"`, 'i').exec(tag);
  return m ? decodeEntities(m[1]) : null;
}

// Element converters (#22, ReDoS): each open tag openRe finds (group 1 its
// name) is paired with the first close tag of that name after it, as
// "<open>[\s\S]*?<\/name\s*>" would, and the element is replaced with
// fn(whole, open, inner). An open with no close after it stays as written, or
// is passed as fn(open tag, open, undefined) when optional; once: only the
// first element. Linear where the regex pair rescanned to the end of the text
// from every open left unclosed (a self-closed "<b />" is one: balanceMarkup
// keeps it as written): the close tags are listed in one pass and each name's
// list is only read forward.
const CLOSE_TAG_RE = /<\/([\w-]+)\s*>/g;
const A_OPEN_RE = /<(a)(?![\w-])([^>]*)>/gi;
const FIGCAPTION_OPEN_RE = /<(figcaption)(?![\w-])[^>]*>/gi;
function replaceElements(text, openRe, fn, { optional = false, once = false } = {}) {
  const closes = new Map();
  for (const c of text.matchAll(CLOSE_TAG_RE)) {
    const k = c[1].toLowerCase();
    if (!closes.has(k)) closes.set(k, { list: [], next: 0 });
    closes.get(k).list.push(c);
  }
  const re = new RegExp(openRe.source, openRe.flags);
  let out = '', pos = 0, m;
  while ((m = re.exec(text))) {
    const from = m.index + m[0].length;
    const cs = closes.get(m[1].toLowerCase());
    while (cs && cs.next < cs.list.length && cs.list[cs.next].index < from) cs.next++;
    const c = cs && cs.list[cs.next];
    if (!c && !optional) { re.lastIndex = m.index + 1; continue; }
    out += text.slice(pos, m.index);
    if (c) {
      const end = c.index + c[0].length;
      out += fn(text.slice(m.index, end), m, text.slice(from, c.index));
      pos = re.lastIndex = end;
    } else {
      out += fn(m[0], m, undefined);
      pos = from;
    }
    if (once) break;
  }
  return out + text.slice(pos);
}

// Without HTML comments, as "<!--[\s\S]*?-->" would, linear: once no "-->"
// is left, no later "<!--" can close.
function stripComments(s) {
  let out = '', pos = 0;
  for (let i = s.indexOf('<!--'); i !== -1; i = s.indexOf('<!--', pos)) {
    const e = s.indexOf('-->', i + 4);
    if (e === -1) break;
    out += s.slice(pos, i);
    pos = e + 3;
  }
  return out + s.slice(pos);
}

// s without its trailing run of the given characters: a loop, where a regex
// "[...]+$" retries from every character of a run that doesn't end the text.
function trimEndOf(s, chars) {
  let e = s.length;
  while (e > 0 && chars.includes(s[e - 1])) e--;
  return s.slice(0, e);
}

function stripTags(html) {
  return html.replace(/<[^>]+>/g, '');
}

// One pass, so "&amp;lt;" is "&lt;" (text), never "<". Named entities other
// than these are left as written.
const NAMED_ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
function decodeEntities(text) {
  return text.replace(/&(?:#(\d+)|#x([0-9a-f]+)|(amp|lt|gt|quot|apos|nbsp));/gi, (_m, dec, hex, name) => {
    if (name) return NAMED_ENTITIES[name.toLowerCase()];
    const cp = dec !== undefined ? parseInt(dec, 10) : parseInt(hex, 16);
    if (!(cp > 0 && cp <= 0x10ffff) || (cp >= 0xd800 && cp <= 0xdfff)) return String.fromCharCode(0xfffd);
    if (isMark(cp)) return '';
    if (cp === 13) return ' ';
    return String.fromCodePoint(cp);
  });
}

try {
  // HTML reads a CR in its source as a line end; one written as a reference is a space.
  const html = (await getHtml()).replace(/\r\n?/g, '\n');
  if (titleOnly) {
    stdout.write(extractTitle(html) + '\n');
  } else {
    const title = extractTitle(html);
    const videos = [];
    const audio = [];
    const md = htmlToMarkdown(html, baseUrl, videos, audio);
    if (title) stdout.write(`# ${title}\n\n`);
    stdout.write(md + '\n');
    if (wantVideos) {
      process.stderr.write(`ARCUS_VIDEOS ${JSON.stringify(videos)}\n`);
      process.stderr.write(`ARCUS_AUDIO ${JSON.stringify(audio)}\n`);
    }
  }
} catch (err) {
  process.stderr.write(`error: ${err.message}\n`);
  process.exit(1);
}
