/* Duroob — «رحلتك جاهزة»: one sentence in, one complete trip out (flight, hotel, getting there, total). */
(function () {
  "use strict";
  const { X, S, ICON, $, $$, esc, sar, addDays, fmtDay, fmtDayLong, fmtMonth, uid, api, save, withLoad, toast, seg, bindSeg, setSeg, hero, party, partyLabel,
    placeName, airline, hhmm, dur, groupPrice, dailyCost, visaOf, gFlights, gHotels, gMaps, waLink, go, more, cityField, bindCity, travelersField,
    bindTravelers, months12, defaultMonth, errorBox } = window.D;
  const R = { res: null, key: "" };
  const STYLES = [["best", tx("الأفضل")], ["cheap", tx("الأرخص")], ["comfort", tx("الأريح")]];

  // Apply a parsed sentence (DX.parseQuery) to the ready-trip request and open the page.
  function peopleFrom(q) {
    if (q.group) S.prefs.people = JSON.parse(JSON.stringify(q.group.people));
    else if (q.people) {  // "أنا وأخوي" = two adults for this trip
      const y = new Date().getFullYear(), ps = [];
      for (let i = 0; i < q.people.adults; i++) ps.push({ by: y - 30 });
      for (let i = 0; i < q.people.children; i++) ps.push({ by: y - 8 });
      for (let i = 0; i < q.people.infants; i++) ps.push({ by: y - 1 });
      S.prefs.people = ps;
    }
  }
  const cityOf = d => d ? (d.city || (D.cityByIata(d.code) || {}).id || "") : "";
  D.readyFrom = (q, text) => {
    const home = S.settings.home || "RUH";
    peopleFrom(q);
    const dest = q.dest, city = dest && dest.city ? dest.city : (dest && D.cityByIata(dest.code) || {}).id || "";
    S.prefs.ready = Object.assign({ style: "best" }, S.prefs.ready, {
      text: text || "", o: q.origin ? q.origin.code : home, city, month: q.month || (q.date ? q.date.slice(0, 7) : defaultMonth()),
      date: q.date || "", nights: q.nights || 5, budget: q.budget ? Math.round(I18N.toSAR(q.budget)) : 0, direct: false, near: false
    });
    save("prefs"); R.res = null; go("#ready");
  };

  const describe = r => {
    const c = X.cities.find(x => x.id === r.city);
    return [c ? L(c) : tx("دروب يختار الوجهة"), r.date ? fmtDay(r.date) : fmtMonth(r.month), P(r.nights, "night"), partyLabel(party()),
      r.budget ? `${tx("بحدود")} ${sar(r.budget)}` : ""].filter(Boolean).join(" · ");
  };

  // ================================================================== «ولا؟»: two ready trips side by side, and a verdict
  const C = { res: null, key: "" };
  D.compareFrom = (q, text) => {
    const a = cityOf(q.dest), b = cityOf(q.dest2);
    if (!a || !b) return toast(tx("ما عرفت وحدة من المدينتين. اكتب اسم المدينة، مثل: إسطنبول ولا تبليسي؟"));
    if (a === b) return toast(tx("اكتب وجهتين مختلفتين، مثل: إسطنبول ولا تبليسي؟"));
    peopleFrom(q);
    S.prefs.compare = { text: text || "", a, b, o: q.origin ? q.origin.code : (S.settings.home || "RUH"),
      month: q.month || (q.date ? q.date.slice(0, 7) : defaultMonth()), date: q.date || "", nights: q.nights || 5,
      budget: q.budget ? Math.round(I18N.toSAR(q.budget)) : 0 };
    save("prefs"); C.res = null; go("#compare");
  };
  const cmpKey = r => JSON.stringify([r.a, r.b, r.o, r.month, r.date, r.nights, S.prefs.people, (S.prefs.ready || {}).alt !== false]);
  D.page("compare", root => {
    const r = S.prefs.compare;
    if (!r || !r.a || !r.b) { go("#home"); return; }
    const A = X.cities.find(x => x.id === r.a), B = X.cities.find(x => x.id === r.b);
    root.innerHTML = `${hero("ready", `${L(A)} ${tx("ولا")} ${L(B)}؟`, "", ["#home", tx("الرئيسية")])}
      <section class="panel panel-pad" style="display:grid;gap:10px">
        <form class="ask ask-light" id="cask" autocomplete="off"><div class="ask-row"><input id="cask-in" value="${esc(r.text || "")}" placeholder="${tx("مثلاً: إسطنبول ولا تبليسي الصيف أنا والعائلة؟")}" aria-label="${tx("اكتب طلبك")}"><button class="btn btn-primary" type="submit">${tx("قارن")}</button></div></form>
        <div class="small muted">${esc([r.date ? fmtDay(r.date) : fmtMonth(r.month), P(r.nights, "night"), partyLabel(party()), tx("من") + " " + placeName(r.o)].join(" · "))}</div>
      </section><div id="c-res"></div>`;
    $("#cask", root).addEventListener("submit", e => {
      e.preventDefault(); const v = $("#cask-in", root).value.trim(); if (!v) return;
      const q = DX.parseQuery(v);
      if (q.intent === "compare") D.compareFrom(q, v); else if (D.runAsk) D.runAsk(q, v); else D.readyFrom(q, v);
    });
    if (C.res && C.key === cmpKey(r)) drawCompare(); else runCompare();
  });
  async function runCompare() {
    const r = S.prefs.compare, p = party(), box = $("#c-res"); if (!box) return;
    C.key = cmpKey(r);
    const params = city => ({ origin: r.o, city, month: r.month, depart: r.date || "", nights: r.nights, adults: p.adults,
      children: p.childAges.join(","), budget: "", style: "best", alt: (S.prefs.ready || {}).alt === false ? "" : "1" });
    try {
      C.res = await withLoad(tx("دروب يرتّب الرحلتين ويقارن بينهم…"), () => Promise.all([api("ready", params(r.a)), api("ready", params(r.b))]));
      if (!C.res.some(x => x.demo)) D.hit("compare");
      drawCompare();
    } catch (e) { box.innerHTML = errorBox(e); }
  }
  const EASE = { easy: 0, mid: 1, hard: 2 };
  const comfy = cl => cl ? Math.abs((cl.hi + cl.lo) / 2 - 23) : 99;  // how far from a pleasant ~23°C
  function cmpFacts(res) {
    const t = totals(res), c = t.c, month = res.depart.slice(0, 7), cl = D.climateOf(c.id, month), v = visaOf(c.country), f = res.flight;
    return { res, t, c, cl, v, f, mins: f ? (f.duration || f.duration_to || null) : null, stops: f ? f.transfers : null };
  }
  function drawCompare() {
    const box = $("#c-res"); if (!box || !C.res) return;
    const [a, b] = C.res.map(cmpFacts), p = party(), both = [a, b];
    // the verdict: price first, then the flight, the weather and the visa
    const cheap = a.t.total <= b.t.total ? a : b, dear = cheap === a ? b : a, gap = Math.round(dear.t.total - cheap.t.total);
    const lines = [], badge = new Map(both.map(x => [x, []]));
    const missing = both.filter(x => !x.f || !x.res.hotel);
    if (missing.length) lines.push(`${tx("ما نقدر نقارن السعر كامل: ما لقينا")} ${missing.map(x => `${!x.f ? tx("طيران") : tx("فندق")} ${esc(L(x.c))}`).join(tx(" ولا "))}`);
    else if (gap >= 50) { lines.push(`<b>${esc(L(cheap.c))}</b> ${tx("أرخص بـ")} <b>${sar(gap)}</b> ${tx("للكل")}`); badge.get(cheap).push(tx("الأرخص")); }
    else lines.push(tx("السعر تقريباً نفسه"));
    if (a.mins && b.mins && Math.abs(a.mins - b.mins) >= 45) { const s = a.mins < b.mins ? a : b; lines.push(`${tx("طيران")} ${esc(L(s.c))} ${tx("أقصر بـ")} ${dur(Math.abs(a.mins - b.mins))}${s.stops === 0 ? " " + tx("ومباشر") : ""}`); badge.get(s).push(tx("طيران أقصر")); }
    else if (a.stops != null && b.stops != null && (a.stops === 0) !== (b.stops === 0)) { const s = a.stops === 0 ? a : b; lines.push(`${tx("طيران")} ${esc(L(s.c))} ${tx("مباشر")}`); badge.get(s).push(tx("مباشر")); }
    if (a.cl && b.cl && Math.abs(comfy(a.cl) - comfy(b.cl)) >= 3) { const s = comfy(a.cl) < comfy(b.cl) ? a : b; lines.push(`${tx("جو")} ${esc(L(s.c))} ${tx("ألطف")} (${s.cl.lo}°–${s.cl.hi}°)`); badge.get(s).push(tx("جو ألطف")); }
    if (a.v && b.v && EASE[a.v.ease] !== EASE[b.v.ease]) { const s = EASE[a.v.ease] < EASE[b.v.ease] ? a : b; lines.push(`${tx("تأشيرة")} ${esc(L(s.c))} ${tx("أسهل")}: ${esc(s.v.label)}`); badge.get(s).push(tx("تأشيرة أسهل")); }
    const card = (x, i) => {
      const { res, t, c, cl, v, f } = x, h = res.hotel;
      return `<article class="panel ready cmp">
        ${h && h.image ? `<div class="ready-cover"><img src="${esc(h.image)}" alt="" referrerpolicy="no-referrer" onerror="this.parentNode.remove()"></div>` : ""}
        <header class="ready-head"><span class="eyebrow">${i + 1}️⃣</span><h2>${esc(L(c))}</h2>
          <div class="muted small">${esc(fmtDay(res.depart))} – ${esc(fmtDay(res.return))} · ${P(res.nights, "night")}${res.from && res.from !== res.origin ? ` · ✈ ${tx("من")} ${esc(placeName(res.from))}` : ""}</div>
          <div class="chip-set">${badge.get(x).map(bd => `<span class="badge cheap">${esc(bd)}</span>`).join("")}</div></header>
        <div class="cmp-total"><span class="small muted">${tx("المجموع كامل")}</span><div class="price-big">${sar(t.total)}</div><span class="small muted">${p.total > 1 ? `${sar(t.total / p.total)} ${tx("للشخص")}` : ""}</span></div>
        <dl class="cmp-rows">
          <dt>${ICON.plane} ${tx("الطيران")}</dt><dd>${f ? `<b class="num">${sar(t.fl)}</b> · ${esc(f.airline_name || airline(f.airline))} · ${f.transfers === 0 ? tx("مباشر") : f.transfers != null ? P(f.transfers, "stop") : ""}${x.mins ? ` · ${esc(dur(x.mins))}` : ""}` : `<span class="muted">${tx("ما لقينا سعر")}</span>`}</dd>
          <dt>${ICON.bed} ${tx("الفندق")}</dt><dd>${h ? `<b class="num">${sar(t.ht)}</b> · ${esc(h.name)}${h.rating ? ` · <span class="num">${Number(h.rating).toFixed(1)}</span>★` : ""}` : `<span class="muted">${tx("ما لقينا فندق")}</span>`}</dd>
          <dt>${ICON.wallet} ${tx("المصروف")}</dt><dd>${t.daily ? `<b class="num">${sar(t.sp)}</b> · ${sar(t.daily)} ${tx("للشخص باليوم")}` : "—"}</dd>
          <dt>${ICON.sun} ${tx("الجو")}</dt><dd>${cl ? `${esc(D.feel(cl))} · ${cl.lo}° – ${cl.hi}°` : "—"}</dd>
          <dt>${ICON.pass} ${tx("التأشيرة")}</dt><dd>${v ? `<span class="${esc(v.cls)}">${esc(v.label)}</span>${v.sure ? "" : tx(" (تأكد)")}` : "—"}</dd>
        </dl>
        <div class="row ready-actions"><button type="button" class="btn btn-primary" data-open="${i}">${tx("افتح هالرحلة")}</button></div>
      </article>`;
    };
    const any = both.some(x => x.res.demo);
    box.innerHTML = `<div class="tweak-note cmp-verdict" role="status"><b>${tx("حكم دروب:")}</b> ${lines.join(" · ")}</div>
      <div class="cmp-grid">${both.map(card).join("")}</div>
      <div class="row" style="justify-content:center"><a class="btn btn-primary" id="c-vote" target="_blank" rel="noopener" href="${esc(waLink(voteText(a, b)))}">${ICON.share} ${tx("أرسلها للقروب يصوّتون")}</a></div>
      <p class="small muted" style="margin:0">${any ? tx("أسعار تجريبية. ") : ""}${S.prefs.compare.date ? "" : tx("كل وجهة بأرخص أيامها في الشهر. ")}${tx("الأسعار وقت البحث وتتغير، والمصروف تقديري.")}</p>`;
    $$("[data-open]", box).forEach(btn => btn.addEventListener("click", () => {
      const x = both[Number(btn.dataset.open)], r = S.prefs.compare;
      S.prefs.ready = Object.assign({ style: "best" }, S.prefs.ready, { text: "", o: r.o, city: x.c.id, month: x.res.depart.slice(0, 7), date: x.res.depart,
        nights: r.nights, budget: r.budget || 0, direct: false, near: false });
      save("prefs"); R.res = x.res; R.key = keyOf(S.prefs.ready); go("#ready");
    }));
  }
  function voteText(a, b) {
    const line = (x, i) => `${i}️⃣ ${L(x.c)}: ${sar(x.t.total)}${party().total > 1 ? ` (${sar(x.t.total / party().total)} ${tx("للشخص")})` : ""}\n   ✈ ${x.f ? sar(x.t.fl) : "—"} · 🏨 ${x.res.hotel ? sar(x.t.ht) : "—"}${x.cl ? ` · ☀ ${x.cl.lo}°–${x.cl.hi}°` : ""}`;
    return [`${L(a.c)} ${tx("ولا")} ${L(b.c)}؟ 🗳️`, `${fmtMonth(a.res.depart.slice(0, 7))} · ${P(a.res.nights, "night")} · ${partyLabel(party())}`, "",
      line(a, 1), line(b, 2), "", tx("ردّوا بـ 1 أو 2 👇"), X.web ? `${tx("قارنتها بدروب")} 🐪 ${location.origin}` : `${tx("قارنتها بدروب")} 🐪`].join("\n");
  }

  D.page("ready", root => {
    const r = S.prefs.ready || (S.prefs.ready = { o: S.settings.home || "RUH", city: "", month: defaultMonth(), nights: 5, budget: 0, style: "best", text: "" });
    root.innerHTML = `${hero("ready", tx("رتّب لي رحلة"), "", ["#home", tx("الرئيسية")])}
      <section class="panel panel-pad" style="display:grid;gap:12px">
        <form class="ask ask-light" id="rask" autocomplete="off">
          <div class="ask-row"><input id="rask-in" value="${esc(r.text || "")}" placeholder="${tx("مثلاً: إسطنبول الشهر الجاي ٥ ليالي أنا وأخوي بحدود ٨ آلاف")}" aria-label="${tx("اكتب طلبك")}"><button class="btn btn-primary" type="submit">${tx("رتّبها")}</button></div>
        </form>
        <div class="small muted" id="r-read">${tx("طلبك:")} ${esc(describe(r))}</div>
        <div class="row" style="align-items:center;gap:10px"><span class="small">${tx("أبيها:")}</span>${seg("rstyle", STYLES, r.style || "best")}</div>
        ${more(`<form id="rform" class="row" style="align-items:end">
          ${cityField("r-city", tx("الوجهة (فاضية = دروب يختار)"), r.city)}
          <div class="field"><label for="r-month">${tx("الشهر")}</label><select class="input" id="r-month">${months12().map(m => `<option value="${m}" ${m === r.month ? "selected" : ""}>${esc(fmtMonth(m))}</option>`).join("")}</select></div>
          <div class="field"><label for="r-nights">${tx("الليالي")}</label><input class="input num" type="number" min="1" max="30" id="r-nights" value="${r.nights || 5}" style="max-width:90px"></div>
          ${travelersField("r-trav")}
          <div class="field"><label for="r-budget">${tx("الميزانية كاملة")} (${I18N.curSym()})</label><input class="input num" type="number" id="r-budget" placeholder="${tx("اختياري")}" value="${r.budget ? Math.round(I18N.fromSAR(r.budget)) : ""}" style="max-width:130px"></div>
          <button class="btn btn-ghost" type="submit">${tx("حدّث")}</button></form>`)}
      </section>
      <div id="r-res"></div>`;
    bindCity(root, "r-city");
    bindTravelers(root, "r-trav");
    bindSeg(root, "rstyle", v => { r.style = v; save("prefs"); run(); });
    if (!("direct" in r)) { r.direct = false; r.near = false; }
    $("#rask", root).addEventListener("submit", e => {
      e.preventDefault(); const v = $("#rask-in", root).value.trim(); if (!v) return;
      const q = DX.parseQuery(v);
      if (q.intent === "umrah") { D.runAsk ? D.runAsk(q) : go("#umrah"); return; }
      if (q.intent === "compare") return D.compareFrom(q, v);
      D.readyFrom(q, v);
    });
    $("#rform", root).addEventListener("submit", e => {
      e.preventDefault();
      const ci = $("#r-city", root);
      Object.assign(r, { city: ci.value.trim() ? ci.dataset.city || r.city : "", month: $("#r-month", root).value, date: "",
        nights: Math.max(1, Math.min(30, Number($("#r-nights", root).value) || 5)), budget: Math.round(I18N.toSAR(Number($("#r-budget", root).value || 0))) });
      save("prefs"); $("#r-read", root).textContent = tx("طلبك:") + " " + describe(r); run();
    });
    const key = keyOf(r);
    if (R.res && R.key === key) draw(); else run();
  });

  const keyOf = r => JSON.stringify([r.o, r.city, r.month, r.date, r.nights, r.budget, r.style, !!r.direct, !!r.near, r.alt !== false, S.prefs.people]);
  async function run(tweak) {
    const r = S.prefs.ready, p = party(), box = $("#r-res"); if (!box) return;
    R.key = keyOf(r);
    R.tweak = tweak || null;  // what «عدّلها بكلمة» changed, and the trip before it, to say what moved
    try {
      R.res = await withLoad(tx("دروب يرتّب رحلتك: الطيران، والفندق، والوصول…"), () => api("ready", {
        origin: r.o, city: r.city || "", month: r.month, depart: r.date || "", nights: r.nights, adults: p.adults,
        children: p.childAges.join(","), budget: r.budget || "", style: r.style || "best", direct: r.direct ? "1" : "", near: r.near ? "1" : "",
        alt: r.alt === false ? "" : "1" }));
      if (!R.res.demo && R.res.error !== "no_dest") D.hit(tweak ? "tweak" : "ready");
      draw();
    } catch (e) { box.innerHTML = errorBox(e); }
  }

  // ------------------------------------------------------------------ «عدّلها بكلمة»: change the trip with one sentence
  const KIN = "(زوجتي|زوجي|المدام|ام العيال|اخوي|اختي|ابوي|امي|ربيعي|صديقي|خويي)";
  function amountIn(s) {  // "بالفين" = 2000, "٣ الاف" = 3000, "1500" = 1500
    if (/(^|\s|ب)الفين(\s|$)/.test(s)) return 2000;
    const m = s.match(/(\d[\d,.]*)\s*(الف|الاف|k)?/);
    if (m) { const n = Number(m[1].replace(/,/g, "")); return m[2] || n < 50 ? n * 1000 : n; }
    return /(^|\s|ب)الف(\s|$)/.test(s) ? 1000 : null;
  }
  function setParty(adults, kids) {
    const y = new Date().getFullYear(), ps = S.prefs.people.slice();
    const isKid = p => y - p.by < 12;
    let grown = ps.filter(p => !isKid(p)), small = ps.filter(isKid);
    if (adults != null) { grown = grown.slice(0, Math.max(1, adults)); while (grown.length < adults) grown.push({ by: y - 30 }); }
    if (kids != null) { small = small.slice(0, kids); while (small.length < kids) small.push({ by: y - 8 }); }
    S.prefs.people = grown.concat(small);
  }
  // Reads a short change ("خلها ٤ ليالي", "أرخص بألفين", "طيران مباشر", "طيب ودبي؟") and applies it. Returns what changed.
  function applyTweak(text, r, res, total) {
    const t = " " + DX.norm(text) + " ", q = DX.parseQuery(text), done = [];
    const p = party(), c = res && X.cities.find(x => x.id === res.city.id);
    // where / from where / when
    if (q.dest && q.dest.city && q.dest.city !== (res && res.city.id)) { r.city = q.dest.city; done.push(tx("الوجهة") + ": " + L(X.cities.find(x => x.id === q.dest.city))); }
    else if (q.dest && !q.dest.city && !q.origin) return { error: tx("هالمدينة ما عندي فنادقها للحين. جرّب مدينة ثانية.") };
    if (q.origin && q.origin.code !== r.o) { r.o = q.origin.code; done.push(tx("من") + " " + D.placeName(r.o)); }
    if (q.date) { r.date = q.date; r.month = q.date.slice(0, 7); done.push(fmtDay(q.date)); }
    else if (q.month && q.month !== r.month) { r.month = q.month; r.date = ""; done.push(fmtMonth(q.month)); }
    // nights
    if (/(زد|زيد|زود|ضيف)\s*ليله|ليله\s*(زياده|زود)|one more night/.test(t)) { r.nights = Math.min(30, r.nights + 1); done.push(P(r.nights, "night")); }
    else if (/(نقص|انقص|شيل)\s*ليله|ليله\s*اقل|one less night/.test(t)) { r.nights = Math.max(1, r.nights - 1); done.push(P(r.nights, "night")); }
    else if (q.nights && q.nights !== r.nights) { r.nights = q.nights; done.push(P(r.nights, "night")); }
    // people
    const kidsM = t.match(/(\d+|[^\s]+)\s*(اطفال|عيال|بزران|اولاد|kids|children)/);
    if (/(لحالي|لوحدي|انا بس|alone|just me)/.test(t)) { setParty(1, 0); done.push(partyLabel(party())); }
    else if (/انا\s*و/.test(t) && q.people) { setParty(q.people.adults, q.people.children || null); done.push(partyLabel(party())); }
    else if (new RegExp(`${KIN}\\s*(بيجي|بتجي|بيجون|معنا|معي|بعد)|(معنا|معي|مع|و)\\s*${KIN}`).test(t)) { setParty(p.adults + 1, null); done.push(partyLabel(party())); }
    else if (/(\d+|[^\s]+)\s*(اشخاص|شخص|نفر|بالغين|كبار|adults?|people)/.test(t) && q.people) { setParty(q.people.adults, null); done.push(partyLabel(party())); }
    if (/(بدون|بلا)\s*(الاطفال|اطفال|العيال|عيال|البزران)/.test(t)) { setParty(null, 0); done.push(partyLabel(party())); }
    else if (kidsM && DX.numIn(kidsM[1])) { setParty(null, DX.numIn(kidsM[1])); done.push(partyLabel(party())); }
    else if (/(طفلين|ولدين|بنتين|ولد وبنت)/.test(t)) { setParty(null, 2); done.push(partyLabel(party())); }
    // which airport: only mine, or also the nearest big one
    if (/(بس|فقط)\s*من\s*مطاري|من\s*مطاري\s*(بس|فقط)|مطاري بس|only (from )?my airport/.test(t)) { if (r.alt !== false) { r.alt = false; done.push(tx("من مطارك بس")); } }
    else if (/(اقرب|اي)\s*مطار\s*(كبير|قريب)|nearest (big )?airport/.test(t)) { if (r.alt === false) { r.alt = true; done.push(tx("أو من أقرب مطار كبير")); } }
    // flight: direct or not
    if (/(مو لازم|مب لازم|عادي)\s*مباشر|عادي\s*(توقف|ترانزيت)/.test(t)) { if (r.direct) { r.direct = false; done.push(tx("الطيران مع توقف عادي")); } }
    else if (/مباشر|بدون (توقف|ترانزيت)|direct|non ?stop/.test(t)) { r.direct = true; done.push(tx("طيران مباشر بس")); }
    // hotel: closer, nicer, cheaper
    const lm = c && c.landmarks && c.landmarks[0];
    if (/(مو لازم|عادي)\s*(قريب|بعيد)|بعيد عادي/.test(t)) { if (r.near) { r.near = false; done.push(tx("الفندق مو لازم قريب")); } }
    else if (!/مطار|airport/.test(t) && /(قريب|اقرب|بالوسط|وسط البلد|بالنص|close|closer|central)/.test(t)) { r.near = true; done.push(tx("فندق قريب من") + " " + (lm ? L(lm) : tx("وسط المدينة"))); }
    const cheaper = t.match(/ارخص\s*(ب\s*)?(\d[\d,.]*\s*(الف|الاف|k)?|الفين|الف)/);
    if (cheaper && total) { const cut = I18N.toSAR(amountIn(cheaper[0].replace(/^ارخص\s*/, "")) || 0); if (cut) { r.budget = Math.max(500, Math.round(total - cut)); r.style = "cheap"; done.push(`${tx("بحدود")} ${sar(r.budget)}`); } }
    else if (/(ارخص|الارخص|رخيص|وفر|cheap)/.test(t)) { r.style = "cheap"; done.push(tx("الأرخص")); }
    else if (/(اريح|مريح|افخم|فخم|احسن فندق|فندق احسن|افضل فندق|فندق افضل|comfort|nicer|fancier|luxury)/.test(t)) { r.style = "comfort"; done.push(tx("الأريح")); }
    else if (/(الافضل|متوازن|الوسط|best)/.test(t)) { r.style = "best"; done.push(tx("الأفضل")); }
    // budget said plainly ("بحدود ٥ آلاف"), or dropped
    if (/(بدون|بلا|انس|شيل)\s*(ال)?ميزاني/.test(t)) { r.budget = 0; done.push(tx("بدون ميزانية")); }
    else if (q.budget && !cheaper) { r.budget = Math.round(I18N.toSAR(q.budget)); done.push(`${tx("بحدود")} ${sar(r.budget)}`); }
    return { done: done.filter((x, i, a) => a.indexOf(x) === i) };
  }
  function tweakBox(res, t) {
    const r = S.prefs.ready, ex = [r.nights > 2 ? tx("خلها") + " " + P(r.nights - 1, "night") : tx("زد ليلة"), tx("أرخص بألف"), tx("طيران مباشر"), tx("فندق أقرب"), tx("أبي فندق أريح")];
    return `<form class="tweak" id="r-tweak" autocomplete="off">
      <label for="r-tweak-in" class="tweak-title">${tx("عدّلها بكلمة")}</label>
      <div class="ask-row"><input id="r-tweak-in" placeholder="${tx("مثلاً: خلها ٤ ليالي، أو زوجتي بتجي معنا، أو طيب ودبي؟")}"><button class="btn btn-primary" type="submit">${tx("عدّل")}</button></div>
      <div class="chip-set">${ex.map(e => `<button type="button" class="chip" data-tw="${esc(e)}">${esc(e)}</button>`).join("")}</div></form>`;
  }
  function bindTweak(box, res, t) {
    const form = $("#r-tweak", box), inp = $("#r-tweak-in", box); if (!form) return;
    const go_ = text => {
      const r = S.prefs.ready, before = { total: t.total, hotel: res.hotel ? res.hotel.name : "", km: res.hotel ? res.hotel.km : null, city: res.city.id };
      const out = applyTweak(text, r, res, t.total);
      if (out.error) return toast(out.error);
      if (!out.done.length) return toast(tx("ما فهمت التعديل. جرّب: «خلها ٤ ليالي» أو «أرخص» أو «طيران مباشر» أو «طيب ودبي؟»"));
      r.text = ""; save("prefs");
      const read = $("#r-read"); if (read) read.textContent = tx("طلبك:") + " " + describe(r);
      setSeg(document, "rstyle", r.style || "best");
      run({ done: out.done, before });
    };
    form.addEventListener("submit", e => { e.preventDefault(); const v = inp.value.trim(); if (v) go_(v); else inp.focus(); });
    $$("[data-tw]", box).forEach(b => b.addEventListener("click", () => go_(b.dataset.tw)));
  }
  // After a tweak: one line on what changed and what it did to the total.
  function tweakNote(res, t) {
    const w = R.tweak; if (!w) return "";
    const b = w.before, bits = [];
    if (b.city === res.city.id && b.total && t.total) {
      const d = Math.round(t.total - b.total);
      if (Math.abs(d) >= 1) bits.push(d < 0 ? `<b class="v-good">${tx("نزلت")} ${sar(-d)}</b>` : `<b class="warn-text">${tx("زادت")} ${sar(d)}</b>`);
      else bits.push(tx("نفس السعر"));
      if (res.hotel && b.hotel && res.hotel.name !== b.hotel) {
        let near = "";
        if (res.hotel.km != null && b.km != null && Math.abs(res.hotel.km - b.km) >= 0.3) near = ` (${res.hotel.km < b.km ? tx("أقرب") : tx("أبعد")} ${Math.abs(res.hotel.km - b.km).toFixed(1)} ${tx("كم")})`;
        bits.push(`${tx("الفندق صار")} ${esc(res.hotel.name)}${near}`);
      }
    }
    return `<div class="tweak-note" role="status">✓ ${tx("عدّلتها:")} ${w.done.map(esc).join(tx("، "))}${bits.length ? " · " + bits.join(" · ") : ""}</div>`;
  }

  function totals(res) {
    const p = party(), f = res.flight, h = res.hotel;
    const c = X.cities.find(x => x.id === res.city.id) || res.city;
    const fl = f ? groupPrice(f, p, false) : null;
    const ht = h ? (h.group_price ? h.night * res.nights : h.night * res.nights * (h.rooms || 1)) : 0;
    const daily = dailyCost(c.country) || 0, sp = daily * res.nights * p.total;
    return { p, c, fl: fl ? fl.total : 0, flEst: fl ? fl.estimated : false, ht, daily, sp, total: (fl ? fl.total : 0) + ht + sp };
  }

  function draw() {
    const box = $("#r-res"), res = R.res; if (!box || !res) return;
    if (res.error === "no_dest") { box.innerHTML = `<div class="panel empty"><b>${tx("ما لقيت وجهة تناسب طلبك")}</b>${tx("جرّب شهر ثاني أو ميزانية أكبر، أو اكتب الوجهة.")}</div>`; return; }
    const r = S.prefs.ready, f = res.flight, h = res.hotel, a = res.arrival, t = totals(res), { p, c } = t;
    const v = visaOf(c.country), budget = r.budget;
    const stops = n => n == null ? "" : n === 0 ? tx("مباشر") : P(n, "stop");
    const from = res.from || res.origin;
    const flightLink = f ? (f.link || gFlights(from, c.iata, res.depart, res.return)) : gFlights(from, c.iata, res.depart, res.return);
    // Leaving from the nearby big airport (Qassim -> Riyadh): say so, how far it is, and what it saves.
    const altLine = res.alt && from !== res.origin ? `<div class="small"><span class="tag">✈ ${tx("من")} ${esc(placeName(from))}</span>
      ${res.home_price ? `${tx("أرخص من")} ${esc(placeName(res.origin))} ${tx("بـ")} <b>${sar(Math.max(0, res.home_price - t.fl))}</b>` : `${tx("ما لقينا رحلة من")} ${esc(placeName(res.origin))} ${tx("بهالتواريخ")}`}
      · ${tx("تبعد عنك حوالي")} ${res.alt.km} ${tx("كم بالسيارة")}</div>` : "";
    const hotelLink = h ? (h.link || gHotels(h.name, c.en)) : gHotels("hotels", c.en);
    const fit = budget ? budget - t.total : null;
    const name = L(c);
    box.innerHTML = `${tweakNote(res, t)}<article class="panel ready">
      ${h && h.image ? `<div class="ready-cover"><img src="${esc(h.image)}" alt="" referrerpolicy="no-referrer" onerror="this.parentNode.remove()"></div>` : ""}
      <header class="ready-head">
        ${res.auto_city ? `<span class="eyebrow">${tx("اخترتها لك: أنسب وجهة لطلبك هالشهر")}</span>` : ""}
        <h2>${esc(name)}</h2>
        <div class="muted">${esc(fmtDayLong(res.depart))} – ${esc(fmtDayLong(res.return))} · ${P(res.nights, "night")} · ${esc(partyLabel(p))}</div>
      </header>
      <ol class="ready-steps">
        <li class="rs"><span class="rs-ic">${ICON.plane}</span><div class="rs-body">
          <div class="rs-top"><b>${tx("الطيران")}</b><b class="num">${f ? sar(t.fl) : "—"}</b></div>
          ${f ? `<div>${esc(f.airline_name || airline(f.airline))}${f.flight_number ? ` · <span class="num">${esc((f.airline || "") + f.flight_number)}</span>` : ""} · ${esc(stops(f.transfers))}</div>
            <div class="small muted">${tx("الذهاب")} ${esc(fmtDay(res.depart))}${hhmm(f.departure_at) ? ` ${esc(hhmm(f.departure_at))}` : ""}${hhmm(f.arrival_at) ? ` ← ${tx("توصل")} ${esc(hhmm(f.arrival_at))}` : ""}${f.duration ? ` (${esc(dur(f.duration))})` : ""} · ${tx("العودة")} ${esc(fmtDay(res.return))}</div>
            <div class="small muted">${p.total > 1 ? tx("السعر لكل المسافرين") + (t.flEst ? tx(" (تقديري)") : "") : tx("السعر للشخص")}${(res.note || []).includes("flight_estimate") ? tx(" · سعر من التقويم، تأكد منه عند الحجز") : ""}</div>`
            : `<div class="small muted">${tx("ما لقيت سعر لهالتاريخ. افتح البحث وشوف الأسعار المباشرة.")}</div>`}
          ${altLine}
          <div class="row" style="gap:6px"><a class="btn btn-primary btn-sm" data-book href="${esc(flightLink)}" target="_blank" rel="noopener">${tx("احجز الطيران")} ${ICON.out}</a>
            ${D.aviaBtn(flightLink, from, c.iata, res.depart, res.return, { adults: p.adults, children: p.children, infants: p.infants })}</div></div></li>
        <li class="rs"><span class="rs-ic">${ICON.route}</span><div class="rs-body">
          <div class="rs-top"><b>${tx("من المطار للفندق")}</b></div>
          ${a ? `<div>${esc(placeName(a.airport))} ← ${esc(h ? h.name : tx("الفندق"))}: ${tx("حوالي")} <b class="num">${a.km}</b> ${tx("كم")} · ${tx("تقريباً")} ${esc(dur(a.minutes))} ${tx("بالسيارة")}</div>` : ""}
          <div class="small muted">${tx("حجز السواق من دروب مباشرة قريباً. للحين تقدر تاخذ تاكسي المطار الرسمي أو أوبر.")}</div>
          ${a ? `<a class="btn btn-ghost btn-sm" href="${esc(a.maps)}" target="_blank" rel="noopener">${ICON.map} ${tx("الطريق في قوقل ماب")}</a>` : ""}</div></li>
        <li class="rs"><span class="rs-ic">${ICON.bed}</span><div class="rs-body">
          <div class="rs-top"><b>${tx("الفندق")}</b><b class="num">${h ? sar(t.ht) : "—"}</b></div>
          ${h ? `<div><b>${esc(h.name)}</b>${h.rating ? ` · <span class="num">${Number(h.rating).toFixed(1)}</span>★` : ""}${h.reviews ? ` <span class="small muted">(${P(h.reviews, "review")})</span>` : ""}</div>
            <div class="small muted">${sar(h.night)} ${tx("لليلة")}${h.group_price ? tx(" لكل الأشخاص") : h.rooms > 1 ? " × " + P(h.rooms, "room") : ""}${h.km != null && h.lm ? ` · ${h.km < 1 ? Math.round(h.km * 1000) + tx(" م") : h.km + tx(" كم")} ${tx("عن")} ${esc(L(h.lm))}` : ""}${h.site ? ` · ${tx("أرخص موقع")}: ${esc(h.site)}` : ""}</div>
            ${h.list_night && h.night > h.list_night * 1.1 ? `<div class="small muted">${tx("تأكدت من السعر الفعلي لعددكم (قائمة قوقل كانت تقول")} ${sar(h.list_night)}).</div>` : ""}
            <div class="row" style="gap:6px"><a class="btn btn-primary btn-sm" data-book href="${esc(hotelLink)}" target="_blank" rel="noopener">${tx("احجز الفندق")} ${ICON.out}</a>
              <a class="btn btn-ghost btn-sm" href="${esc(gMaps(h.name, c.en))}" target="_blank" rel="noopener">${ICON.map} ${tx("مكانه")}</a></div>`
            : `<div class="small muted">${tx("ما لقيت فندق بأسعار لهالتواريخ.")}</div><a class="btn btn-ghost btn-sm" href="#hotels">${tx("دوّر في الفنادق")}</a>`}</div></li>
        <li class="rs"><span class="rs-ic">${ICON.wallet}</span><div class="rs-body">
          <div class="rs-top"><b>${tx("المصروف هناك")}</b><b class="num">${t.daily ? sar(t.sp) : "—"}</b></div>
          <div class="small muted">${t.daily ? `${tx("تقريباً")} ${sar(t.daily)} ${tx("للشخص باليوم: أكل ومواصلات وجولات")}` : tx("ما عندنا تقدير للمصروف في هالبلد.")}</div></div></li>
        <li class="rs"><span class="rs-ic">${ICON.pass}</span><div class="rs-body">
          <div class="rs-top"><b>${tx("قبل ما تسافر")}</b></div>
          <div class="chip-set">${v ? `<span class="chip ${esc(v.cls)}">${esc(v.label)}${v.sure ? "" : tx(" (تأكد)")}</span>` : ""}<span class="chip">${tx("شريحة eSIM للبلد")}</span><span class="chip">${tx("تأمين سفر")}</span></div>
          <button type="button" class="btn btn-ghost btn-sm" data-place="${esc(c.id)}" data-date="${esc(res.depart)}">${tx("الصلاة والمساجد والمطاعم الحلال")}</button></div></li>
      </ol>
      <footer class="ready-total">
        <div><span class="small muted">${tx("المجموع كامل")}</span><div class="price-big">${sar(t.total)}</div><span class="small muted">${p.total > 1 ? `${sar(t.total / p.total)} ${tx("للشخص")}` : ""}</span></div>
        ${fit == null ? "" : fit >= 0 ? `<span class="badge cheap">${tx("داخل ميزانيتك")} · ${tx("يبقى لك")} ${sar(fit)}</span>`
          : `<span class="badge warn">${tx("فوق ميزانيتك بـ")} ${sar(-fit)}</span>`}
      </footer>
      ${res.demo ? "" : tweakBox(res, t)}
      <div class="row ready-actions">
        <button type="button" class="btn btn-primary" id="r-watch" ${res.demo ? "disabled" : ""}>${ICON.bell} ${(S.watches || []).some(w => w.id === watchId(res)) ? tx("تراقبها ✓") : tx("راقبها")}</button>
        <button type="button" class="btn btn-ghost" id="r-save">${ICON.scroll} ${tx("احفظها في رحلاتي")}</button>
        <a class="btn btn-ghost" href="${esc(waLink(shareText(res, t)))}" target="_blank" rel="noopener">${ICON.share} ${tx("أرسلها بالواتساب")}</a>
        ${STYLES.filter(([k]) => k !== res.style).map(([k, l]) => `<button type="button" class="btn btn-ghost" data-rstyle="${k}">${tx("أبيها")} ${esc(l)}</button>`).join("")}
      </div>
      <p class="small muted" style="margin:0">${res.demo ? tx("أسعار تجريبية. ") : ""}${tx("الأسعار وقت البحث وتتغير. تأكد منها في صفحة الحجز. المصروف تقديري.")}</p>
    </article>`;
    $("#r-save", box).addEventListener("click", () => saveTrip(res, t));
    bindTweak(box, res, t);
    const wb = $("#r-watch", box);
    wb.addEventListener("click", async () => { if (await watchTrip(res, t) !== false) { D.hit("watch"); wb.innerHTML = `${ICON.bell} ${tx("تراقبها ✓")}`; } });
    $$("[data-rstyle]", box).forEach(b => b.addEventListener("click", () => {
      S.prefs.ready.style = b.dataset.rstyle; save("prefs");
      $$('[data-seg="rstyle"] button').forEach(x => x.setAttribute("aria-pressed", x.dataset.v === b.dataset.rstyle)); run();
    }));
  }

  // «رحلتك تحت عيني»: watch the whole trip (flight + hotel) and alert when it drops.
  const watchId = res => `w:trip:${res.from || res.origin}:${res.city.id}:${res.depart}:${res.return}`;
  async function watchTrip(res, t) {
    const c = t.c, f = res.flight, h = res.hotel, p = t.p;
    if (!f || !h) { toast(tx("نحتاج طيران وفندق عشان نراقب الرحلة كاملة.")); return false; }
    await D.addWatch({ id: watchId(res), kind: "trip", label: `${tx("رحلة")} ${L(c)} · ${fmtDay(res.depart)} – ${fmtDay(res.return)}`,
      last: t.fl + t.ht, checked: Math.floor(Date.now() / 1000),
      params: { key: `${res.from || res.origin}-${c.iata}-${res.depart}-${res.return}`, origin: res.from || res.origin, destination: c.iata, depart: res.depart, return: res.return,
        adults: p.adults, children: p.childAges.join(","), direct: f.transfers === 0 ? "1" : "",
        token: h.group_price ? h.token || "" : "", query: `${h.name} ${c.en}`, hotel_id: h.group_price ? "" : h.id, per_room: h.per_room || "", rooms: h.rooms || 1 } });
  }

  function shareText(res, t) {
    const c = t.c, f = res.flight, h = res.hotel;
    return [`${tx("رحلتي من دروب")} 🐪`, `${L(c)} · ${fmtDay(res.depart)} – ${fmtDay(res.return)} (${P(res.nights, "night")})`,
      f ? `✈️ ${f.airline_name || airline(f.airline)}: ${sar(t.fl)}` : "", h ? `🏨 ${h.name}: ${sar(t.ht)}` : "",
      t.daily ? `💳 ${tx("المصروف")}: ${sar(t.sp)}` : "", `${tx("المجموع")}: ${sar(t.total)}`].filter(Boolean).join("\n");
  }

  async function saveTrip(res, t) {
    const c = t.c, f = res.flight, h = res.hotel;
    const items = [];
    const from = res.from || res.origin;
    if (f) items.push({ type: "flight", title: `${placeName(from)} – ${L(c)}`, sub: `${f.airline_name || airline(f.airline)} · ${fmtDay(res.depart)} – ${fmtDay(res.return)}`, price: t.fl, link: f.link || gFlights(from, c.iata, res.depart, res.return), date: res.depart });
    if (h) items.push({ type: "hotel", title: h.name, sub: `${L(c)} · ${fmtDay(res.depart)} – ${fmtDay(res.return)}`, price: t.ht, link: h.link || gMaps(h.name, c.en), date: res.depart, city: c.id });
    if (res.arrival) items.push({ type: "note", title: tx("من المطار للفندق"), sub: `${tx("حوالي")} ${res.arrival.km} ${tx("كم")} · ${dur(res.arrival.minutes)}`, link: res.arrival.maps, date: res.depart });
    const trip = { id: uid(), name: `${tx("رحلة")} ${L(c)} · ${fmtMonth(res.depart.slice(0, 7))}`, created: Date.now(),
      items: items.map(i => Object.assign({ id: uid(), added: Date.now() }, i)), members: party().names, expenses: [] };
    S.trips = (S.trips || []).concat([trip]);
    await save("trips");
    toast(tx("انحفظت في رحلاتي ✓"), "good");
  }
})();
