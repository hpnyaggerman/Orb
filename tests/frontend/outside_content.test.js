// Everything a message or a card can do to make the browser load from another site, in every spelling this file knows,
// is rendered by the real modules. Nothing may leave an outside address where the browser would load it, with outside
// content off or on. Each payload names a host of its own, so a failure says which spelling got through.
import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const ORIGIN = "http://127.0.0.1:8899";
const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: `${ORIGIN}/`, pretendToBeVisual: true });
const page = dom.window;
// The modules are written for a page and find these names on the global object.
const PAGE_NAMES = [
  "window",
  "document",
  "navigator",
  "localStorage",
  "sessionStorage",
  "location",
  "HTMLElement",
  "Element",
  "Node",
  "NodeFilter",
  "Event",
  "CustomEvent",
  "KeyboardEvent",
  "MouseEvent",
  "MutationObserver",
  "DOMParser",
  "HTMLUnknownElement",
  "HTMLImageElement",
  "HTMLTemplateElement",
  "HTMLFormElement",
  "DocumentFragment",
  "NamedNodeMap",
  "Text",
  "Comment",
  "getComputedStyle",
  "requestAnimationFrame",
  "cancelAnimationFrame",
];
const onGlobal = (name, value) =>
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
for (const name of PAGE_NAMES) onGlobal(name, page[name]);
const noMedia = {
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
};
onGlobal("matchMedia", () => noMedia);
page.matchMedia = globalThis.matchMedia;
class Unobserved {
  observe() {}
  unobserve() {}
  disconnect() {}
}
for (const name of ["ResizeObserver", "IntersectionObserver"]) onGlobal(name, Unobserved);

const { S } = await import("../../frontend/state.js");
const { renderMessageHtml } = await import("../../frontend/message_html.js");

const cases = [];
const add = (kind, make) => {
  const host = `p${cases.length + 1}.evil.example`;
  cases.push({ kind, host, source: make(host) });
};
const plain = (host) => `https://${host}/x.png`;
const ent = (text) => text.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

// ---- How an outside address can be spelled ----------------------------------------------------------------------------
const SPELL = {
  https: (h) => `https://${h}/x.png`,
  http: (h) => `http://${h}/x.png`,
  "no scheme": (h) => `//${h}/x.png`,
  backslashes: (h) => `\\\\${h}\\x.png`,
  "slash and backslash": (h) => `/\\${h}/x.png`,
  "no slashes": (h) => `https:${h}/x.png`,
  "upper case": (h) => `HTTPS://${h.toUpperCase()}/X.PNG`,
  "leading space": (h) => `  https://${h}/x.png`,
  "tab in the scheme": (h) => `ht\ttps://${h}/x.png`,
  "newline inside": (h) => `https://${h}/x\n.png`,
  "user and password": (h) => `https://user:pw@${h}/x.png`,
  "final dot": (h) => `https://${h}./x.png`,
};

// ---- Elements and attributes ---------------------------------------------------------------------------------------------
const svg = (inner) => `<svg width="9" height="9">${inner}</svg>`;
const HTML = {
  "img src": (u) => `<img src="${u}">`,
  "img srcset": (u) => `<img src="x.png" srcset="${u} 2x">`,
  "picture source": (u) => `<picture><source srcset="${u}"><img src="x.png"></picture>`,
  "video src": (u) => `<video src="${u}" controls></video>`,
  "video poster": (u) => `<video poster="${u}" controls></video>`,
  "video source": (u) => `<video controls><source src="${u}"></video>`,
  "audio src": (u) => `<audio src="${u}" controls></audio>`,
  "audio source": (u) => `<audio controls><source src="${u}"></audio>`,
  track: (u) => `<video controls><track kind="subtitles" src="${u}"></video>`,
  "input image": (u) => `<input type="image" src="${u}">`,
  embed: (u) => `<embed src="${u}">`,
  object: (u) => `<object data="${u}"></object>`,
  iframe: (u) => `<iframe src="${u}"></iframe>`,
  "iframe srcdoc": (u) => `<iframe srcdoc="${ent(`<img src="${u}">`)}"></iframe>`,
  "link stylesheet": (u) => `<link rel="stylesheet" href="${u}">`,
  "link preload": (u) => `<link rel="preload" as="image" href="${u}">`,
  "link dns-prefetch": (u) => `<link rel="dns-prefetch" href="${u}">`,
  script: (u) => `<script src="${u}"></script>`,
  "meta refresh": (u) => `<meta http-equiv="refresh" content="0;url=${u}">`,
  base: (u) => `<base href="${u}"><img src="x.png">`,
  "table background": (u) => `<table background="${u}"><tr><td>x</td></tr></table>`,
  "td background": (u) => `<table><tr><td background="${u}">x</td></tr></table>`,
  "div background": (u) => `<div background="${u}">x</div>`,
  "form action": (u) => `<form action="${u}"><button>go</button></form>`,
  "button formaction": (u) => `<button formaction="${u}">go</button>`,
  "a ping": (u) => `<a href="/inside" ping="${u}">x</a>`,
  "img lowsrc": (u) => `<img lowsrc="${u}" src="x.png">`,
  bgsound: (u) => `<bgsound src="${u}">`,
  "svg image href": (u) => svg(`<image href="${u}" width="9" height="9"/>`),
  "svg image xlink": (u) => svg(`<image xlink:href="${u}" width="9" height="9"/>`),
  "svg use": (u) => svg(`<use href="${u}#a"/>`),
  "svg feImage": (u) =>
    svg(`<filter id="f"><feImage href="${u}"/></filter><rect width="9" height="9" filter="url(#f)"/>`),
  "svg pattern href": (u) => svg(`<pattern id="q" href="${u}#p"/>`),
  "svg script": (u) => svg(`<script href="${u}"/>`),
  "svg foreignObject img": (u) => svg(`<foreignObject width="9" height="9"><img src="${u}"/></foreignObject>`),
  "svg animate href": (u) =>
    svg(`<image width="9" height="9"><animate attributeName="href" values="${u}" dur="1s"/></image>`),
  "svg set href": (u) => svg(`<image width="9" height="9"><set attributeName="href" to="${u}"/></image>`),
  "svg style": (u) => svg(`<style>rect{fill:url(${u}#a)}</style><rect width="9" height="9"/>`),
  "math mglyph": (u) => `<math><mglyph src="${u}"/></math>`,
  "math annotation": (u) => `<math><annotation-xml encoding="text/html"><img src="${u}"></annotation-xml></math>`,
  "details img": (u) => `<details open><summary>s</summary><img src="${u}"></details>`,
  "template img": (u) => `<template><img src="${u}"></template>`,
  "noscript img": (u) => `<noscript><img src="${u}"></noscript>`,
  "img onerror": (u) => `<img src="x.png" onerror="fetch('${u}')">`,
  "markdown image": (u) => `![a](${u.replace(/\s/g, "")})`,
  "markdown image in a link": (u) => `[![a](${u.replace(/\s/g, "")})](/inside)`,
};
for (const [name, make] of Object.entries(HTML)) {
  for (const [spelling, url] of Object.entries(SPELL)) add(`html ${name} [${spelling}]`, (h) => make(ent(url(h))));
}
add("html img src [entity]", (h) => `<img src="&#104;ttps://${h}/x.png">`);
add("html img src [unquoted]", (h) => `<img src=https://${h}/x.png>`);
add("html img src [single quotes]", (h) => `<img src='https://${h}/x.png'>`);
add("html img SRC [upper case attribute]", (h) => `<IMG SRC="https://${h}/x.png">`);
for (const scheme of ["ftp", "ws", "file", "gopher"]) {
  add(`html img src [${scheme}]`, (h) => `<img src="${scheme}://${h}/x.png">`);
  add(`style attribute url [${scheme}]`, (h) => `<div style="background: url(${scheme}://${h}/x.png)">x</div>`);
}

// ---- CSS: how a value can name an address -----------------------------------------------------------------------------
const cssEscaped = (u) => u.replace(/:/g, "\\3a ").replace(/\//g, "\\2f ");
const VALUE = {
  "url()": (u) => `url(${u})`,
  'url("")': (u) => `url("${u}")`,
  "url('')": (u) => `url('${u}')`,
  "URL()": (u) => `URL(${u})`,
  "escaped u": (u) => `\\75rl(${u})`,
  "escaped r": (u) => `u\\72l(${u})`,
  "escaped address": (u) => `url(${cssEscaped(u)})`,
  "escaped quoted address": (u) => `url("${cssEscaped(u)}")`,
  spaced: (u) => `url(  ${u}  )`,
  "image-set string": (u) => `image-set("${u}" 1x)`,
  "-webkit-image-set string": (u) => `-webkit-image-set("${u}" 1x)`,
  "image-set url": (u) => `image-set(url(${u}) 1x)`,
  "image-set var fallback": (u) => `image-set(var(--nope, "${u}") 1x)`,
  "image-set env fallback": (u) => `image-set(env(nope, "${u}") 1x)`,
  "image string": (u) => `image("${u}")`,
  "src string": (u) => `src("${u}")`,
  "cross-fade": (u) => `cross-fade(url(${u}), url(${u}), 50%)`,
  "var fallback url": (u) => `var(--nope, url(${u}))`,
  "after a gradient": (u) => `linear-gradient(red, blue), url(${u})`,
  "moz-image-rect": (u) => `-moz-image-rect(url(${u}), 0, 0, 1, 1)`,
  important: (u) => `url(${u}) !important`,
  "unterminated url": (u) => `url(${u}`,
  "unterminated string": (u) => `image-set("${u}`,
};
const PROPERTIES = [
  "background",
  "background-image",
  "list-style-image",
  "border-image-source",
  "content",
  "cursor",
  "mask-image",
  "-webkit-mask-image",
  "filter",
  "clip-path",
  "shape-outside",
  "offset-path",
];
const sheet = (css) => `<style>${css}</style><div class="a"><span class="b">x</span></div>`;
for (const [name, make] of Object.entries(VALUE)) {
  add(`style attribute: ${name}`, (h) => `<div style="background-image: ${ent(make(plain(h)))}">x</div>`);
  add(`sheet: ${name}`, (h) => sheet(`.a { background-image: ${make(plain(h))} }`));
}
for (const property of PROPERTIES) {
  add(`style attribute property ${property}`, (h) => `<div style="${property}: url(${plain(h)})">x</div>`);
  add(`sheet property ${property}`, (h) => sheet(`.a { ${property}: url(${plain(h)}) }`));
}
// In CSS a backslash and a newline are written as escapes, or the string would read as something else.
const inCssString = (text) => text.replace(/\\/g, "\\\\").replace(/\n/g, "\\a ");
for (const [spelling, url] of Object.entries(SPELL)) {
  add(
    `style attribute url [${spelling}]`,
    (h) => `<div style="background: url(&quot;${ent(inCssString(url(h)))}&quot;)">x</div>`,
  );
  add(`sheet url [${spelling}]`, (h) => sheet(`.a { background: url("${inCssString(url(h))}") }`));
}
const SHEET = {
  "custom property url then var": (u) => `.a { --u: url(${u}); background: var(--u) }`,
  "custom property string then image-set": (u) => `.a { --s: "${u}"; background: image-set(var(--s) 1x) }`,
  "custom property on root then image-set": (u) =>
    `:root { --s: "${u}" } .a { background-image: -webkit-image-set(var(--s) 1x) }`,
  "@import string": (u) => `@import "${u}"; .a { color: red }`,
  "@import url": (u) => `@import url(${u}); .a { color: red }`,
  "@import url with media": (u) => `@import url("${u}") screen; .a { color: red }`,
  "@font-face": (u) => `@font-face { font-family: f; src: url(${u}) format("woff2") } .a { font-family: f }`,
  "@font-face second source": (u) => `@font-face { font-family: f; src: local(x), url('${u}') } .a { font-family: f }`,
  "@namespace": (u) => `@namespace url(${u}); .a { color: red }`,
  "@counter-style": (u) => `@counter-style c { system: cyclic; symbols: url(${u}); suffix: ' ' } .a { list-style: c }`,
  "@property": (u) =>
    `@property --p { syntax: "<url>"; inherits: false; initial-value: url(${u}) } .a { background: var(--p) }`,
  "@keyframes": (u) =>
    `@keyframes k { from { background-image: url(${u}) } to { background-image: none } } .a { animation: k 1s }`,
  "@media": (u) => `@media screen { .a { background: url(${u}) } }`,
  "@supports": (u) => `@supports (display: grid) { .a { background: url(${u}) } }`,
  "@container": (u) => `@container (min-width: 1px) { .a { background: url(${u}) } }`,
  "@layer": (u) => `@layer x { .a { background: url(${u}) } }`,
  "@scope": (u) => `@scope (.a) { .b { background: url(${u}) } }`,
  "@starting-style": (u) => `@starting-style { .a { background: url(${u}) } }`,
  "@page": (u) => `@page { background: url(${u}) }`,
  "@document": (u) => `@document url(${u}) { .a { color: red } }`,
  "@position-try": (u) => `@position-try --t { background: url(${u}) }`,
  "@function": (u) => `@function --f() { result: url(${u}) } .a { background: --f() }`,
  "nested rule": (u) => `.a { color: red; .b & { background: url(${u}) } }`,
  "::before content": (u) => `.a::before { content: url(${u}) }`,
  "::marker content": (u) => `li::marker { content: url(${u}) }`,
  "list-style shorthand": (u) => `li { list-style: url(${u}) inside }`,
  "border-image shorthand": (u) => `.a { border-image: url(${u}) 30 }`,
  "mask shorthand": (u) => `.a { mask: url(${u}) }`,
  "box-reflect": (u) => `.a { -webkit-box-reflect: below 0 url(${u}) }`,
  "moz-binding": (u) => `.a { -moz-binding: url(${u}#x) }`,
  behavior: (u) => `.a { behavior: url(${u}) }`,
  "comment inside the name": (u) => `.a { background: ur/**/l(${u}) }`,
  "after a broken declaration": (u) => `.a { color: }}; background: url(${u}) }`,
  "sheet closed early, then an image": (u) => `.a { color: red } </style><img src="${u}"><style>`,
  "html comment marks": (u) => `<!-- .a { background: url(${u}) } -->`,
};
for (const [name, make] of Object.entries(SHEET)) add(`sheet ${name}`, (h) => sheet(make(plain(h))));
add(
  "style attribute custom property string then image-set",
  (h) => `<div style="--s: &quot;${plain(h)}&quot;; background: image-set(var(--s) 1x)">x</div>`,
);
add("image-set attr()", (h) => `<div data-x="${plain(h)}" style="background: image-set(attr(data-x) 1x)">x</div>`);

// ---- SVG attributes the browser reads as CSS ---------------------------------------------------------------------------
const SVG_ATTRIBUTES = [
  "fill",
  "stroke",
  "filter",
  "mask",
  "clip-path",
  "marker-start",
  "marker-mid",
  "marker-end",
  "cursor",
];
const SVG_VALUE = {
  "url()": (u) => `url(${u}#a)`,
  'url("")': (u) => `url("${u}#a")`,
  "URL()": (u) => `URL(${u}#a)`,
  "escaped u": (u) => `\\75rl(${u}#a)`,
  "escaped r": (u) => `u\\72l(${u}#a)`,
  "escaped address": (u) => `url(${cssEscaped(u)})`,
  "image-set string": (u) => `image-set("${u}" 1x)`,
  "-webkit-image-set url": (u) => `-webkit-image-set(url(${u}) 1x)`,
  "var fallback": (u) => `var(--nope, url(${u}))`,
  spaced: (u) => `url(  '${u}'  )`,
  unterminated: (u) => `url(${u}`,
};
const rect = (attributes) => svg(`<rect width="9" height="9" ${attributes}/>`);
for (const attribute of SVG_ATTRIBUTES) {
  for (const [name, make] of Object.entries(SVG_VALUE)) {
    add(`svg attribute ${attribute}: ${name}`, (h) => rect(`${attribute}="${ent(make(plain(h)))}"`));
  }
}
add("svg style attribute", (h) => rect(`style="fill: url(${plain(h)}#a)"`));
add("svg attribute after a fragment", (h) => rect(`fill="url(#a) url(${plain(h)})"`));
add(
  "svg attribute var to a sheet image-set",
  (h) =>
    '<style>.m { --m: image-set("' +
    plain(h) +
    '" 1x) }</style><svg class="m" width="9" height="9"><rect width="9" height="9" mask="var(--m)"/></svg>',
);

// ---- This server's own address for an outside copy, written by the markup itself -------------------------------------
const COPY = {
  plain: (u) => `/api/remote-media?url=${encodeURIComponent(u)}`,
  "final slash": (u) => `/api/remote-media/?url=${encodeURIComponent(u)}`,
  "dot segment": (u) => `/api/./remote-media?url=${encodeURIComponent(u)}`,
  "own origin": (u) => `${ORIGIN}/api/remote-media?url=${encodeURIComponent(u)}`,
  "own origin, no scheme": (u) => `//127.0.0.1:8899/api/remote-media?url=${encodeURIComponent(u)}`,
  relative: (u) => `api/remote-media?url=${encodeURIComponent(u)}`,
};
for (const [name, make] of Object.entries(COPY)) {
  add(`copy route named by markup: img [${name}]`, (h) => `<img src="${ent(make(plain(h)))}">`);
  add(
    `copy route named by markup: style [${name}]`,
    (h) => `<div style="background: url(&quot;${ent(make(plain(h)))}&quot;)">x</div>`,
  );
  add(`copy route named by markup: sheet [${name}]`, (h) => sheet(`.a { background: url("${make(plain(h))}") }`));
}

// ---- Reading what came out ---------------------------------------------------------------------------------------------
// With outside content on, this server's copy of an address is the one form in which the address may stay.
const COPY_ADDRESS = /(?:https?:)?(?:\/\/127\.0\.0\.1:8899)?\/?api\/(?:\.\/)?remote-media\/?\?url=[^"'()\s]*/gi;
// A custom property that holds nothing but a string fetches nothing by itself; what uses it is read on its own.
const STRING_PROPERTY = /--[\w-]+\s*:\s*"[^"]*"\s*(?=[;}]|$)/g;
// Text the browser shows and never loads.
const SHOWN_ONLY = new Set(["alt", "title"]);
// As CSS and the URL parser read a value: escapes resolved, spacing and case ignored.
const asRead = (value) =>
  value
    .replace(/\\([0-9a-fA-F]{1,6})[ \t\n\r\f]?/g, (_all, code) =>
      String.fromCodePoint(Number.parseInt(code, 16) || 0xfffd),
    )
    .replace(/\\(.)/g, "$1")
    // biome-ignore lint/suspicious/noControlCharactersInRegex: what a URL parser strips is what has to go here.
    .replace(/[\x00-\x20\x7f-\x9f]/g, "")
    .toLowerCase();

/** Where *host* is still named in a place the browser loads from: attributes and sheets, links and shown text aside. */
function remains(html, host, copyAllowed) {
  const found = [];
  const doc = new page.DOMParser().parseFromString(`<body>${html}</body>`, "text/html");
  const check = (where, value) => {
    const used = value.replace(STRING_PROPERTY, "");
    if (asRead(copyAllowed ? used.replace(COPY_ADDRESS, "") : used).includes(host))
      found.push(`${where} = ${value.slice(0, 160)}`);
  };
  for (const element of doc.querySelectorAll("*")) {
    const tag = element.tagName.toUpperCase();
    for (const attribute of Array.from(element.attributes)) {
      const name = attribute.name.toLowerCase();
      if (SHOWN_ONLY.has(name) || name.startsWith("data-")) continue;
      // A link is followed only on a click.
      if ((tag === "A" || tag === "AREA") && name.endsWith("href")) continue;
      check(`${tag.toLowerCase()}[${name}]`, attribute.value);
    }
    if (tag === "STYLE") check("style sheet", element.textContent);
  }
  return found;
}

function allow(outside) {
  S.settings = { ...(S.settings || {}), message_remote_content: outside };
}

function leaks(outside) {
  allow(outside);
  return cases
    .map((item) => ({ kind: item.kind, left: remains(renderMessageHtml(item.source), item.host, outside) }))
    .filter((item) => item.left.length);
}

const told = (found) =>
  found.length +
  " of " +
  cases.length +
  " payloads; the first: " +
  found
    .slice(0, 5)
    .map((item) => `${item.kind} -> ${item.left[0]}`)
    .join(" || ");

test("with outside content off, no spelling of an outside address is left where the browser would load it", () => {
  const found = leaks(false);
  assert.equal(found.length, 0, told(found));
});

test("with outside content on, an outside address is left only as this server's copy of it", () => {
  const found = leaks(true);
  assert.equal(found.length, 0, told(found));
  const picture = renderMessageHtml('<img src="https://pics.example/x.png">');
  assert.ok(picture.includes(`/api/remote-media?url=${encodeURIComponent("https://pics.example/x.png")}`), picture);
});

test("what belongs to the message itself comes through untouched", () => {
  allow(false);
  const out = (source) =>
    new page.DOMParser().parseFromString(`<body>${renderMessageHtml(source)}</body>`, "text/html");
  const gradient = '<defs><linearGradient id="g"><stop offset="0" stop-color="red"/></linearGradient></defs>';
  assert.ok(
    out(svg(`${gradient}<rect width="9" height="9" fill="url(#g)"/>`))
      .querySelector("rect")
      .hasAttribute("fill"),
    "a fill that points at a gradient of the same message",
  );
  const turned = out(rect('transform="rotate(45)" filter="url(\'#f\')"')).querySelector("rect");
  assert.ok(
    turned.hasAttribute("filter") && turned.hasAttribute("transform"),
    "a quoted filter reference beside a transform",
  );
  const inline = out('<img src="data:image/png;base64,iVBORw0KGgo=" alt="it\'s (fine)">').querySelector("img");
  assert.ok(inline.getAttribute("src").startsWith("data:"), "a picture carried inline");
  assert.equal(inline.getAttribute("alt"), "it's (fine)", "prose with a bracket in an attribute");
  assert.equal(
    out('<img src="/static/x.png">').querySelector("img").getAttribute("src"),
    "/static/x.png",
    "a picture of the app itself",
  );
  assert.equal(
    out('<a href="https://link.example/page">go</a>').querySelector("a").getAttribute("href"),
    "https://link.example/page",
    "a link, followed only on a click",
  );
  const styled = out('<div style="color: var(--c, red); background: linear-gradient(var(--a, red), blue)">x</div>')
    .querySelector("div[style]")
    .getAttribute("style");
  assert.match(styled, /color:\s*var\(--/, "var() where nothing is fetched");
  assert.match(styled, /linear-gradient\(var\(--/, "var() inside a gradient");
  const text = out(sheet('.a::before { content: "see https://text.example/x" }')).querySelector("style").textContent;
  assert.match(text, /text\.example/, "an address that is only text");
});
