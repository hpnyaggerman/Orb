// Where an address in model-written or card-written markup leads, and what the page loads in its place. The browser never
// fetches outside content itself: the server fetches it (GET /api/remote-media, through the proxy in force) and keeps a
// copy, and the page is pointed at that copy.

const FETCHED_PATH = "/api/remote-media";
// Stands in for the page's address where there is no page, so that a relative address still reads as the app's own.
const NO_PAGE = "http://orb.invalid/";

/** The address relative ones resolve against: the page's own, as the browser would use it. */
function pageBase() {
  const base = globalThis.document?.baseURI || "";
  return /^https?:/i.test(base) ? base : NO_PAGE;
}

/** This server's copy of the outside address *url*. */
function fetchedUrl(url) {
  return `${FETCHED_PATH}?url=${encodeURIComponent(url)}`;
}

/** The outside address behind one of this server's copies; *src* itself when it is not one. */
export function sourceOf(src) {
  try {
    const parsed = new URL(src, pageBase());
    return (parsed.pathname === FETCHED_PATH && parsed.searchParams.get("url")) || src;
  } catch {
    return src;
  }
}

/** The site an address names, for telling the user what was not loaded. */
export function siteOf(url) {
  try {
    return new URL(url, pageBase()).host;
  } catch {
    return "";
  }
}

/**
 * What markup may load in place of *url*: the address itself while it stays inside the app (relative, the app's own
 * origin, or carried inline as data), this server's copy of an outside address when *allowOutside* is set, and null when
 * outside content is off, the address is not a web address, or it cannot be read. The address is resolved the way the
 * browser resolves it, so no spelling of an outside address reads as an inside one.
 */
export function loadableUrl(url, allowOutside) {
  const base = pageBase();
  let parsed;
  try {
    parsed = new URL(url, base);
  } catch {
    return null;
  }
  if (parsed.protocol === "data:" || parsed.protocol === "blob:") return url;
  if (parsed.origin === new URL(base).origin) {
    // This server's copy of an outside address is outside content too, whoever wrote its address into the markup.
    return allowOutside || parsed.pathname.replace(/\/+$/, "") !== FETCHED_PATH ? url : null;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
  return allowOutside ? fetchedUrl(parsed.href) : null;
}
