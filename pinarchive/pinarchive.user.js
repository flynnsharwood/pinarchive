// ==UserScript==
// @name         pinarchive
// @namespace    pinarchive
// @version      1.1
// @description  Marks archived images and dims AI images on Pinterest; finds copies of archived images on any page.
// @match        *://*/*
// @noframes
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        unsafeWindow
// @connect      127.0.0.1
// @run-at       document-start
// ==/UserScript==

(function () {
  "use strict";
  const SERVER = "http://127.0.0.1:__PORT__";
  const TOKEN = "__TOKEN__";

  function ask(path, data) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "POST",
        url: SERVER + path,
        headers: { "Content-Type": "application/json", "X-Pinarchive-Token": TOKEN },
        data: JSON.stringify(data),
        timeout: 300000,
        onload: r => {
          try {
            const answer = JSON.parse(r.responseText);
            r.status === 200 ? resolve(answer) : reject(new Error(answer.error));
          } catch (e) { reject(new Error("unexpected answer")); }
        },
        onerror: () => reject(new Error("pinarchive isn't running. Start it with: pinarchive serve")),
        ontimeout: () => reject(new Error("no answer in time")),
      });
    });
  }

  const ON_PINTEREST = /(^|\.)pinterest\.[a-z.]+$/.test(location.hostname);
  const whenReady = f => document.readyState === "loading"
    ? document.addEventListener("DOMContentLoaded", f, { once: true }) : f();

  // --- Pinterest: which pins are AI? ------------------------------------------------------
  // Only reads the answers that Pinterest's own page asks for. No requests of its own, and
  // nothing in the answers is changed.

  const ai = new Map(); // pin id or image hash -> reason
  const AI_TEXT = /\b(?:midjourney|stable ?diffusion|sdxl|dall[-·• ]e|ai[- ]?(?:generated|art|artwork|artist|image|portrait|girl|model)s?|(?:made|created|generated) (?:with|by|using) ai|generative ai|leonardo ?ai|nightcafe|civitai)\b|#ai(?![\w-])/i;
  const NOT_AI = /\b(?:no|not|non|anti|without|against|never)[- ]?ai\b|#noai/i;
  const AI_SITE = /(?:^|\.)(?:midjourney\.com|civitai\.com|lexica\.art|openart\.ai|leonardo\.ai|nightcafe\.studio|playground\.com|seaart\.ai|tensor\.art|prompthero\.com|pixai\.art)$/i;

  const filled = v => Array.isArray(v) ? v.length > 0 : Boolean(v);

  function aiReason(pin) {
    if (["gen_ai_topics", "genAiTopics", "ai_disclosures", "aiDisclosures"].some(k => filled(pin[k])))
      return "labelled by Pinterest";
    try { if (AI_SITE.test(new URL(pin.link).hostname)) return "links to " + new URL(pin.link).hostname; } catch { /* no link */ }
    const text = [pin.title, pin.grid_title, pin.description, pin.grid_description, pin.closeup_description,
      pin.gridTitle, pin.gridDescription].filter(s => typeof s === "string").join(" \n ");
    const found = NOT_AI.test(text) ? null : AI_TEXT.exec(text);
    return found ? `mentions "${found[0]}"` : null;
  }

  function readPins(root) {
    const todo = [root];
    let added = false;
    while (todo.length) {
      const o = todo.pop();
      if (!o || typeof o !== "object") continue;
      if (typeof o.id === "string" && o.images && typeof o.images === "object") {
        const reason = aiReason(o);
        if (reason) {
          added = true;
          ai.set(o.id, reason);
          for (const size of Object.values(o.images)) {
            const hash = /\/([0-9a-f]{32})\.\w+$/.exec(size?.url || "")?.[1];
            if (hash) ai.set(hash, reason);
          }
        }
      }
      for (const value of Object.values(o)) if (value && typeof value === "object") todo.push(value);
    }
    if (added) later();
  }

  function readAnswer(url, get) {
    if (!/\/resource\/|graphql/i.test(String(url))) return;
    try {
      const data = get();
      readPins(typeof data === "string" ? JSON.parse(data) : data);
    } catch { /* not JSON */ }
  }

  function listen() {
    const page = unsafeWindow;
    const share = f => (typeof exportFunction === "function" ? exportFunction(f, page) : f);
    const open = page.XMLHttpRequest.prototype.open;
    page.XMLHttpRequest.prototype.open = share(function (method, url, ...rest) {
      this.addEventListener("load", share(() => readAnswer(url,
        () => (this.responseType === "" || this.responseType === "text" ? this.responseText : this.response))));
      return open.call(this, method, url, ...rest);
    });
    // what was already in the page when it loaded
    whenReady(() => {
      for (const s of document.querySelectorAll("script[type='application/json']"))
        try { readPins(JSON.parse(s.textContent)); } catch { /* not JSON */ }
    });
  }

  // --- Pinterest: outline archived images, dim AI images ----------------------------------

  const known = new Map(); // pin id or image hash -> folders, or null if not archived
  const hashOf = img => (/pinimg\.com\/.*\/([0-9a-f]{32})\.\w+$/.exec(img.currentSrc || img.src) || [])[1];
  const pinOf = img => (/\/pin\/([\w-]+)/.exec(img.closest("a[href*='/pin/']")?.href || "") || [])[1];
  let timer = null, pause = 0;

  const pinImages = () => [...document.querySelectorAll("img[src*='pinimg.com']")]
    .map(img => ({ img, hash: hashOf(img), pin: pinOf(img) })).filter(i => i.hash);

  function setMark(img, name, value) {
    if (value ? img.dataset[name] === value : !(name in img.dataset)) return;
    if (value) img.dataset[name] = value; else delete img.dataset[name];
    const { pinarchive, pinarchiveAi } = img.dataset;
    const title = [pinarchive && "Archived: " + pinarchive, pinarchiveAi && "AI: " + pinarchiveAi].filter(Boolean);
    if (title.length) img.title = title.join("\n"); else img.removeAttribute("title");
  }

  // Pinterest reuses its elements while scrolling, so marks are also taken away again
  function markAi() {
    for (const { img, hash, pin } of pinImages()) setMark(img, "pinarchiveAi", ai.get(hash) || ai.get(pin));
  }

  async function markArchived() {
    const images = pinImages();
    const pins = [...new Set(images.map(i => i.pin).filter(p => p && !known.has(p)))].slice(0, 1000);
    const hashes = [...new Set(images.map(i => i.hash).filter(h => !known.has(h)))].slice(0, 1000);
    if (pins.length || hashes.length) {
      const found = await ask("/archived", { pins, images: hashes });
      for (const key of [...pins, ...hashes]) known.set(key, found[key] || null);
    }
    for (const { img } of images) { // look again: the page may have changed while waiting
      const folders = known.get(hashOf(img)) || known.get(pinOf(img));
      setMark(img, "pinarchive", folders && folders.join(", "));
    }
  }

  function later() {
    if (timer) return;
    timer = setTimeout(async () => {
      timer = null;
      markAi();
      if (Date.now() < pause) return;
      try { await markArchived(); } catch (e) {
        pause = Date.now() + 60000; // server not running: try again in a minute
        console.info("pinarchive:", e.message);
      }
    }, 400);
  }

  const AI_MODES = { dim: "dimmed", hide: "hidden", show: "shown" };

  if (ON_PINTEREST) {
    listen();
    whenReady(() => {
      const style = document.createElement("style");
      style.textContent = `img[data-pinarchive]{outline:4px solid #fabd2f!important;outline-offset:-4px}
        html[data-pinarchive-ai=dim] img[data-pinarchive-ai]{opacity:.15!important;transition:opacity .15s}
        html[data-pinarchive-ai=dim] img[data-pinarchive-ai]:hover{opacity:1!important}
        html[data-pinarchive-ai=hide] img[data-pinarchive-ai]{visibility:hidden!important}`;
      document.head.append(style);
      const setMode = mode => { document.documentElement.dataset.pinarchiveAi = mode; };
      setMode(GM_getValue("ai", "dim"));
      GM_registerMenuCommand("AI images: dim, hide or show", () => {
        const modes = Object.keys(AI_MODES);
        const mode = modes[(modes.indexOf(document.documentElement.dataset.pinarchiveAi) + 1) % modes.length];
        GM_setValue("ai", mode);
        setMode(mode);
        const { say } = panel();
        say(`AI images are now ${AI_MODES[mode]}. ${document.querySelectorAll("img[data-pinarchive-ai]").length} on this page.`);
      });
      new MutationObserver(later).observe(document.body,
        { childList: true, subtree: true, attributes: true, attributeFilter: ["src", "href"] });
      later();
    });
  }

  // --- any page, only when asked: compare its images with the archive ---------------------

  function candidates(img) {
    const urls = [];
    const link = img.closest("a[href]")?.href;
    if (link && /\.(jpe?g|png|webp)(\?.*)?$/i.test(link)) urls.push(link);
    const sets = [img.srcset, ...[...(img.closest("picture")?.querySelectorAll("source") || [])].map(s => s.srcset)];
    const sized = sets.filter(Boolean).flatMap(set => [...set.matchAll(/(\S+)\s+([\d.]+)[wx]\s*(?:,|$)/g)])
      .map(m => [m[1], parseFloat(m[2])]).sort((a, b) => b[1] - a[1]);
    if (sized.length) urls.push(sized[0][0]);
    const src = img.currentSrc || img.src;
    if (src) {
      const original = src.replace(/(i\.pinimg\.com\/)(?:\d+x\d*(?:_RS)?)\//, "$1originals/");
      if (original !== src) urls.push(original);
      urls.push(src);
    }
    return [...new Set(urls.map(u => { try { return new URL(u, location.href).href; } catch { return ""; } }))]
      .filter(u => /^https?:/.test(u)).slice(0, 3);
  }

  function panel() {
    document.getElementById("pinarchive-panel")?.remove();
    const host = document.createElement("div");
    host.id = "pinarchive-panel";
    host.style.cssText = "all:initial;position:fixed;right:16px;bottom:16px;z-index:2147483647";
    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = `section{box-sizing:border-box;width:min(380px,calc(100vw - 32px));max-height:70vh;
      overflow:auto;padding:14px 16px;border-radius:8px;border:1px solid #665c54;background:#282828;
      color:#ebdbb2;font:14px/1.45 system-ui,sans-serif}
      header{display:flex;gap:12px;justify-content:space-between;align-items:start}
      button{font:inherit;color:inherit;background:#3c3836;border:1px solid #665c54;border-radius:6px;
      padding:2px 10px;cursor:pointer} ul{list-style:none;margin:10px 0 0;padding:0}
      li{padding:8px 0;border-top:1px solid #504945;overflow-wrap:anywhere} a{color:#fabd2f}`;
    const box = document.createElement("section"), head = document.createElement("header");
    const status = document.createElement("span"), close = document.createElement("button");
    const list = document.createElement("ul");
    status.setAttribute("role", "status");
    close.textContent = "Close";
    close.onclick = () => host.remove();
    head.append(status, close); box.append(head, list); root.append(style, box);
    document.documentElement.append(host);
    return { say: text => { status.textContent = text; }, list };
  }

  const MIRROR = { added: "Added as a mirror.", known: "Already a mirror.",
    "not uploaded": "Link saved; no mirror, because this image isn't in imgUploader." };

  function row(result) {
    const li = document.createElement("li"), a = document.createElement("a");
    a.href = result.url; a.target = "_blank"; a.rel = "noreferrer";
    a.textContent = result.path;
    const sizes = `${result.found.join("×")} here, ${result.archived.join("×")} archived. `;
    li.append(a, document.createElement("br"), sizes +
      (result.larger ? "Better resolution. " : result.enlarged ? "Only an enlarged copy, not saved. " : "") +
      (MIRROR[result.mirror] || ""));
    return li;
  }

  let running = false;
  async function checkPage() {
    if (running) return;
    running = true;
    const { say, list } = panel();
    try {
      const seen = new Set(), images = [];
      for (const img of document.images) {
        if (Math.max(img.naturalWidth, img.width) < 150 || Math.max(img.naturalHeight, img.height) < 150) continue;
        const urls = candidates(img);
        if (urls.length && !seen.has(urls[0])) { seen.add(urls[0]); images.push(urls); }
      }
      let matches = 0, larger = 0, failed = 0;
      for (let i = 0; i < images.length; i += 12) {
        say(`Checking ${i} of ${images.length} images. ${matches} archived so far.`);
        for (const r of await ask("/match", { page: location.href, images: images.slice(i, i + 12) })) {
          if (!r) continue;
          if (r.error) { failed++; continue; }
          matches++;
          if (r.larger) { larger++; list.prepend(row(r)); } else list.append(row(r));
        }
      }
      say(`${images.length} images checked: ${matches} are in the archive, ${larger} in better resolution here.` +
        (failed ? ` ${failed} could not be downloaded.` : ""));
    } catch (e) { say("Stopped: " + e.message); }
    running = false;
  }

  GM_registerMenuCommand("Find archived images on this page", checkPage);
})();
