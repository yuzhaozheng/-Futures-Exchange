/* ==========================================================================
   策略台 · Design Language — 交互
   无依赖；所有演示控件都可真实操作
   ========================================================================== */
(function () {
  "use strict";

  const root = document.documentElement;
  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => Array.from(scope.querySelectorAll(sel));
  const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  /* ---------- Toast ---------- */
  const toastEl = $("#toast");
  const toastText = $("#toastText");
  const toastIcon = $(".toast-icon", toastEl);
  let toastTimer = 0;

  function showToast(message, kind) {
    if (!message) return;
    toastText.textContent = message;
    toastIcon.style.color = kind === "error" ? "var(--down)" : "var(--up)";
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toastEl.classList.remove("show"), 2600);
  }

  /* ---------- Theme ---------- */
  const themeBtn = $("#themeBtn");
  const themeMeta = $('meta[name="theme-color"]');
  const THEME_KEY = "sig-showcase-theme";

  function setTheme(theme, persist) {
    root.dataset.theme = theme;
    themeBtn.setAttribute("aria-pressed", String(theme === "dark"));
    themeBtn.title = theme === "dark" ? "切换到浅色外观" : "切换到深色外观";
    if (themeMeta) themeMeta.content = theme === "dark" ? "#0B0B0C" : "#F5F5F7";
    if (persist) {
      try { localStorage.setItem(THEME_KEY, theme); } catch (e) {}
    }
    updateSwatches();
    updateMotionMeta();
  }

  themeBtn.addEventListener("click", () => {
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    setTheme(next, true);
    showToast(next === "dark" ? "已切换到深色外观" : "已切换到浅色外观");
  });

  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
  if (systemDark.addEventListener) {
    systemDark.addEventListener("change", (event) => {
      let saved = null;
      try { saved = localStorage.getItem(THEME_KEY); } catch (e) {}
      if (!saved) setTheme(event.matches ? "dark" : "light", false);
    });
  }

  /* ---------- Segmented control ---------- */
  function initSeg(seg, options) {
    if (!seg) return { setValue() {}, relayout() {} };
    const buttons = $$(":scope > button", seg);
    const pill = $(".seg-pill", seg);
    let value = options.value;

    seg.setAttribute("role", "radiogroup");
    buttons.forEach((button) => button.setAttribute("role", "radio"));

    function activeButton() {
      return buttons.find((b) => b.getAttribute("aria-checked") === "true") || buttons[0];
    }

    function layout() {
      const active = activeButton();
      if (!active || !pill) return;
      const width = active.offsetWidth;
      const left = active.offsetLeft - 3;
      pill.style.width = width ? width + "px" : "0px";
      pill.style.transform = "translateX(" + (left > 0 ? left : 0) + "px)";
    }

    function mark(next) {
      value = next;
      buttons.forEach((b) => {
        const on = b.dataset.value === next;
        b.setAttribute("aria-checked", String(on));
        b.tabIndex = on ? 0 : -1;
      });
    }

    function setValue(next, fire) {
      if (!buttons.some((b) => b.dataset.value === next)) return;
      mark(next);
      layout();
      if (fire && options.onChange) options.onChange(next);
    }

    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        if (value === btn.dataset.value) return;
        setValue(btn.dataset.value, true);
      });
      btn.addEventListener("keydown", (event) => {
        const dir = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1
          : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
        if (!dir) return;
        event.preventDefault();
        const index = buttons.indexOf(btn);
        const next = buttons[(index + dir + buttons.length) % buttons.length];
        next.click();
        next.focus();
      });
    });

    mark(value);
    window.requestAnimationFrame(layout);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(layout);
    if ("ResizeObserver" in window) new ResizeObserver(layout).observe(seg);
    window.addEventListener("resize", layout);

    return {
      setValue(next, fire) {
        const changed = value !== next;
        setValue(next, false);
        if (changed && fire && options.onChange) options.onChange(next);
      },
      relayout: layout,
      get value() { return value; },
    };
  }

  /* ---------- Compare ---------- */
  const board = $("#compareBoard");
  const beforePanel = $('.ba[data-mode="before"]', board);
  const afterPanel = $('.ba[data-mode="after"]', board);

  function setCompare(mode) {
    if (mode !== "before" && mode !== "after") return;
    board.dataset.compare = mode;
    const pairs = [[beforePanel, mode === "before"], [afterPanel, mode === "after"]];
    pairs.forEach(([panel, active]) => {
      panel.setAttribute("aria-hidden", String(!active));
      panel.inert = !active;
    });
    navCompare.setValue(mode, false);
    compareSeg.setValue(mode, false);
  }

  const navCompare = initSeg($("#navCompare"), { value: "after", onChange: setCompare });
  const compareSeg = initSeg($("#compareSeg"), { value: "after", onChange: setCompare });
  setCompare("after");

  /* ---------- Cards ---------- */
  const cardSeg = $("#cardSeg");
  const cardViews = $$(".card-view");
  initSeg(cardSeg, {
    value: "overview",
    onChange(view) {
      cardViews.forEach((card) => {
        const active = card.dataset.view === view;
        card.hidden = !active;
        if (active) {
          card.classList.remove("card-view");
          void card.offsetWidth;
          card.classList.add("card-view");
        }
      });
    },
  });

  /* ---------- Type scale ---------- */
  const specimen = $("#typeSpecimen");
  initSeg($("#typeScaleSeg"), {
    value: "m",
    onChange(scale) {
      specimen.dataset.scale = scale;
      showToast(scale === "l" ? "示例字号 1.18×：正文不截断" : scale === "s" ? "示例字号 0.86×" : "示例字号恢复默认");
    },
  });

  /* ---------- Nav: mobile sheet + scroll spy ---------- */
  const navSheet = $("#navSheet");
  const navMenuBtn = $("#navMenuBtn");

  function closeNavSheet(restoreFocus) {
    if (navSheet.hidden) return;
    navSheet.hidden = true;
    navMenuBtn.setAttribute("aria-expanded", "false");
    if (restoreFocus) navMenuBtn.focus();
  }

  navMenuBtn.addEventListener("click", () => {
    const open = navSheet.hidden;
    navSheet.hidden = !open;
    navMenuBtn.setAttribute("aria-expanded", String(open));
    if (open) {
      const first = $("a", navSheet);
      if (first) first.focus({ preventScroll: true });
    }
  });

  $$("a", navSheet).forEach((a) => a.addEventListener("click", () => closeNavSheet(false)));

  document.addEventListener("click", (event) => {
    if (navSheet.hidden) return;
    if (navSheet.contains(event.target) || navMenuBtn.contains(event.target)) return;
    closeNavSheet(false);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !navSheet.hidden) closeNavSheet(true);
  });

  window.addEventListener("resize", () => {
    if (window.innerWidth > 900) closeNavSheet(false);
  });

  const navLinks = $$(".nav-links a[data-nav]");
  const watched = navLinks
    .map((a) => ({ link: a, section: $(a.getAttribute("href")) }))
    .filter((item) => item.section);
  let spyFrame = 0;

  function spy() {
    spyFrame = 0;
    const y = window.scrollY + 140;
    let current = watched[0];
    watched.forEach((item) => {
      if (item.section.offsetTop <= y) current = item;
    });
    navLinks.forEach((a) => a.removeAttribute("aria-current"));
    if (current) current.link.setAttribute("aria-current", "true");
  }

  function requestSpy() {
    if (spyFrame) return;
    spyFrame = window.requestAnimationFrame(spy);
  }

  window.addEventListener("scroll", requestSpy, { passive: true });
  requestSpy();

  /* ---------- Menus ---------- */
  const menuTriggers = [
    { trigger: $("#moreBtn"), menu: $("#moreMenu") },
    { trigger: $("#periodSelect"), menu: $("#periodMenu") },
  ].filter((pair) => pair.trigger && pair.menu);

  let activeMenu = null;

  function menuItems(menu) {
    return $$('[role^="menuitem"]', menu);
  }

  function placeMenu(menu, trigger) {
    const r = trigger.getBoundingClientRect();
    menu.hidden = false;
    const m = menu.getBoundingClientRect();
    let left = r.left;
    let top = r.bottom + 8;
    if (left + m.width > window.innerWidth - 12) left = window.innerWidth - m.width - 12;
    if (top + m.height > window.innerHeight - 12) top = r.top - m.height - 8;
    left = Math.min(Math.max(12, left), Math.max(12, window.innerWidth - m.width - 12));
    top = Math.min(Math.max(12, top), Math.max(12, window.innerHeight - m.height - 12));
    menu.style.left = left + "px";
    menu.style.top = top + "px";
  }

  function openMenu(menu, trigger) {
    closeMenu(false);
    placeMenu(menu, trigger);
    trigger.setAttribute("aria-expanded", "true");
    activeMenu = { menu, trigger };
    const items = menuItems(menu);
    if (items[0]) items[0].focus({ preventScroll: true });
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onMenuKey, true);
    window.addEventListener("scroll", onMenuScroll, true);
  }

  function onMenuScroll() {
    if (activeMenu) closeMenu(false);
  }

  function closeMenu(restoreFocus) {
    if (!activeMenu) return;
    const { menu, trigger } = activeMenu;
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    activeMenu = null;
    document.removeEventListener("pointerdown", onPointerDown, true);
    document.removeEventListener("keydown", onMenuKey, true);
    window.removeEventListener("scroll", onMenuScroll, true);
    if (restoreFocus) trigger.focus({ preventScroll: true });
  }

  function onPointerDown(event) {
    if (!activeMenu) return;
    if (activeMenu.menu.contains(event.target) || activeMenu.trigger.contains(event.target)) return;
    closeMenu(false);
  }

  function onMenuKey(event) {
    if (!activeMenu) return;
    const items = menuItems(activeMenu.menu);
    const index = items.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(true);
    } else if (event.key === "Tab") {
      closeMenu(false);
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const dir = event.key === "ArrowDown" ? 1 : -1;
      const next = items[(Math.max(index, 0) + dir + items.length) % items.length];
      if (next) next.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      if (items[0]) items[0].focus();
    } else if (event.key === "End") {
      event.preventDefault();
      if (items[items.length - 1]) items[items.length - 1].focus();
    }
  }

  menuTriggers.forEach(({ trigger, menu }) => {
    trigger.addEventListener("click", () => {
      if (activeMenu && activeMenu.menu === menu) closeMenu(true);
      else openMenu(menu, trigger);
    });
  });

  /* More menu actions */
  const moreMenu = $("#moreMenu");
  const periodMenu = $("#periodMenu");
  const periodValue = $("#periodValue");
  const periodLabels = { "15m": "15 分钟", "1h": "1 小时", "4h": "4 小时", "1d": "1 天" };
  const annotationsState = { annotate: false, compact: false };

  if (moreMenu) {
    $$('[role^="menuitem"]', moreMenu).forEach((item) => {
      item.addEventListener("click", () => {
        const action = item.dataset.action;
        if (action === "refresh") {
          refreshHero();
          showToast("已刷新本机数据");
        } else if (action === "copy") {
          copyText(snapshotText()).then((ok) =>
            showToast(ok ? "已复制当前行情快照" : "复制失败，请检查浏览器权限")
          );
        } else if (action === "export") {
          showToast("演示：导出会生成 CSV，未在此页保存");
        } else if (action === "annotate") {
          annotationsState.annotate = !annotationsState.annotate;
          item.setAttribute("aria-checked", String(annotationsState.annotate));
          document.body.classList.toggle("show-annotations", annotationsState.annotate);
          showToast(annotationsState.annotate ? "信号标注：开" : "信号标注：关");
        } else if (action === "compact") {
          annotationsState.compact = !annotationsState.compact;
          item.setAttribute("aria-checked", String(annotationsState.compact));
          document.body.classList.toggle("is-compact", annotationsState.compact);
          showToast(annotationsState.compact ? "紧凑密度：开" : "紧凑密度：关");
        } else if (action === "delete") {
          closeMenu(false);
          const alert = $("#alertDemo");
          if (alert && !alert.open) alert.showModal();
          return;
        }
        closeMenu(true);
      });
    });
  }

  if (periodMenu) {
    $$('[role^="menuitem"]', periodMenu).forEach((item) => {
      item.addEventListener("click", () => {
        periodMenu.querySelectorAll("[aria-checked]").forEach((b) =>
          b.setAttribute("aria-checked", String(b === item))
        );
        periodValue.textContent = periodLabels[item.dataset.value] || item.textContent.trim();
        closeMenu(true);
        showToast("K 线周期已切换为 " + (periodLabels[item.dataset.value] || item.dataset.value));
      });
    });
  }

  /* ---------- Dialogs ---------- */
  $$("[data-open]").forEach((trigger) => {
    trigger.addEventListener("click", () => {
      const dialog = document.getElementById(trigger.dataset.open);
      if (!dialog || dialog.open) return;
      dialog.showModal();
      if (dialog.id === "sheetDemo") {
        window.requestAnimationFrame(() => freqSeg.relayout());
      }
    });
  });

  $$("dialog").forEach((dialog) => {
    $$("[data-close]", dialog).forEach((btn) => {
      btn.addEventListener("click", () => dialog.close("cancel"));
    });
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      const outside =
        event.clientX < r.left || event.clientX > r.right ||
        event.clientY < r.top || event.clientY > r.bottom;
      if (outside) dialog.close("dismiss");
    });
  });

  const sheetForm = $("#sheetForm");
  const emailInput = $("#emailInput");
  const emailField = $("#emailField");
  const emailError = $("#emailError");
  const freqSeg = initSeg($("#freqSeg"), { value: "realtime" });

  function setEmailInvalid(invalid) {
    emailField.classList.toggle("is-invalid", invalid);
    emailError.hidden = !invalid;
    if (invalid) emailInput.setAttribute("aria-invalid", "true");
    else emailInput.removeAttribute("aria-invalid");
  }

  if (sheetForm) {
    sheetForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const valid = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(emailInput.value.trim());
      if (!valid) {
        setEmailInvalid(true);
        emailInput.focus();
        return;
      }
      setEmailInvalid(false);
      $("#sheetDemo").close("saved");
      showToast("通知设置已保存");
    });
    emailInput.addEventListener("input", () => setEmailInvalid(false));
  }

  $("#alertOpen")?.addEventListener("click", () => {
    const alert = $("#alertDemo");
    if (alert && !alert.open) alert.showModal();
  });

  $("#alertDelete")?.addEventListener("click", () => {
    $("#alertDemo").close("delete");
    showToast("策略已删除（演示）");
  });

  /* ---------- Generic toast triggers ---------- */
  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-toast]");
    if (trigger) showToast(trigger.dataset.toast);
  });

  /* ---------- Loading button ---------- */
  const loadingBtn = $("#loadingBtn");
  const loadingLabel = $("#loadingLabel");
  const loadingSpinner = $("#loadingSpinner");

  if (loadingBtn) {
    loadingBtn.addEventListener("click", () => {
      if (loadingBtn.getAttribute("aria-busy") === "true") return;
      loadingBtn.setAttribute("aria-busy", "true");
      loadingSpinner.hidden = false;
      loadingLabel.textContent = "保存中…";
      window.setTimeout(() => {
        loadingSpinner.hidden = true;
        loadingBtn.setAttribute("aria-busy", "false");
        loadingLabel.textContent = "已保存";
        showToast("更改已保存");
        window.setTimeout(() => { loadingLabel.textContent = "保存更改"; }, 1800);
      }, 1400);
    });
  }

  /* ---------- Contract validation ---------- */
  const symbolInput = $("#symbolInput");
  const symbolField = symbolInput?.closest(".field");
  const symbolError = $("#symbolError");

  function validateSymbol(announce) {
    const raw = symbolInput.value.trim().toUpperCase();
    const valid = /^[A-Z]{2,6}_USDT$/.test(raw);
    symbolField.classList.toggle("is-invalid", !valid);
    if (symbolError) symbolError.hidden = valid;
    if (valid) {
      symbolInput.removeAttribute("aria-invalid");
      symbolInput.value = raw;
    } else {
      symbolInput.setAttribute("aria-invalid", "true");
    }
    if (announce) {
      if (valid) showToast("合约代码有效：" + raw);
      else showToast("请检查合约代码格式", "error");
    }
    return valid;
  }

  if (symbolInput) {
    symbolInput.addEventListener("input", () => {
      symbolField.classList.remove("is-invalid");
      if (symbolError) symbolError.hidden = true;
    });
    symbolInput.addEventListener("blur", () => {
      if (symbolInput.value.trim()) validateSymbol(false);
    });
  }

  $("#validateBtn")?.addEventListener("click", () => validateSymbol(true));
  $("#resetFormBtn")?.addEventListener("click", () => {
    symbolInput.value = "";
    symbolField.classList.remove("is-invalid");
    if (symbolError) symbolError.hidden = true;
    symbolInput.removeAttribute("aria-invalid");
    symbolInput.focus();
    showToast("已重置");
  });

  /* ---------- Search ---------- */
  const searchInput = $("#searchInput");
  const searchClear = $("#searchClear");
  const searchEcho = $("#searchEcho");

  function syncSearch() {
    const value = searchInput.value.trim();
    searchClear.hidden = !value;
    searchEcho.textContent = value ? "搜索「" + value + "」 · 按 Esc 清空" : "";
  }

  searchInput?.addEventListener("input", syncSearch);
  searchInput?.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      searchInput.value = "";
      syncSearch();
    }
  });
  searchClear?.addEventListener("click", () => {
    searchInput.value = "";
    syncSearch();
    searchInput.focus();
  });

  /* ---------- Stepper ---------- */
  let quantity = 1;
  const stepValue = $("#stepValue");
  const stepDown = $("#stepDown");
  const stepUp = $("#stepUp");

  function renderQuantity() {
    stepValue.textContent = String(quantity);
    stepDown.disabled = quantity <= 1;
    stepUp.disabled = quantity >= 99;
  }

  stepDown?.addEventListener("click", () => {
    quantity = Math.max(1, quantity - 1);
    renderQuantity();
  });
  stepUp?.addEventListener("click", () => {
    quantity = Math.min(99, quantity + 1);
    renderQuantity();
  });
  renderQuantity();

  /* ---------- Slider ---------- */
  const riskRange = $("#riskRange");
  const riskValue = $("#riskValue");

  function renderRange() {
    const min = Number(riskRange.min);
    const max = Number(riskRange.max);
    const value = Number(riskRange.value);
    const pct = ((value - min) / (max - min)) * 100;
    riskRange.style.setProperty("--range-pct", pct + "%");
    riskValue.textContent = value.toFixed(1) + "%";
  }

  riskRange?.addEventListener("input", renderRange);
  renderRange();

  /* ---------- Motion preference ---------- */
  const motionSwitch = $("#motionSwitch");
  const MOTION_KEY = "sig-showcase-motion";

  function applyMotion(reduce, persist) {
    root.dataset.motion = reduce ? "reduce" : "normal";
    if (motionSwitch) motionSwitch.checked = reduce;
    if (persist) {
      try { localStorage.setItem(MOTION_KEY, reduce ? "reduce" : "normal"); } catch (e) {}
    }
    updateMotionMeta();
  }

  if (motionSwitch) {
    const initialReduce = root.dataset.motion === "reduce" || prefersReduced.matches;
    if (initialReduce) applyMotion(true, false);
    motionSwitch.addEventListener("change", () => {
      applyMotion(motionSwitch.checked, true);
      showToast(motionSwitch.checked ? "已减少动态效果" : "已恢复动态效果");
    });
  }

  prefersReduced.addEventListener?.("change", (event) => {
    updateMotionMeta();
    if (event.matches) applyMotion(true, false);
  });

  function updateMotionMeta() {
    const meta = $("#motionMeta");
    if (!meta) return;
    const reduce = root.dataset.motion === "reduce" || prefersReduced.matches;
    meta.textContent = reduce ? "已减少动态 · 过渡立即完成" : "280ms · cubic-bezier(.2,.8,.2,1)";
  }
  updateMotionMeta();

  /* ---------- Motion demo ---------- */
  const motionPlay = $("#motionPlay");
  const motionDot = $("#motionDot");
  let motionAtEnd = false;

  motionPlay?.addEventListener("click", () => {
    const track = motionDot.parentElement;
    const travel = Math.max(0, track.clientWidth - 24 - 20);
    if (motionAtEnd) {
      motionDot.style.transition = "none";
      motionDot.style.transform = "translate(0, -50%)";
      void motionDot.offsetWidth;
      motionDot.style.transition = "";
      motionAtEnd = false;
      window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
        motionDot.style.transform = "translate(" + travel + "px, -50%)";
        motionAtEnd = true;
      }));
    } else {
      motionDot.style.transform = "translate(" + travel + "px, -50%)";
      motionAtEnd = true;
    }
  });

  /* ---------- Color tokens: contrast, copy ---------- */
  const swatches = $$(".swatch");
  const copyAllBtn = $("#copyAllBtn");

  function parseColor(value) {
    if (!value) return null;
    const v = value.trim();
    if (v.startsWith("#")) {
      let hex = v.slice(1);
      if (hex.length === 3) hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
      if (hex.length !== 6) return null;
      const n = parseInt(hex, 16);
      return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 1];
    }
    const match = v.match(/rgba?\(([^)]+)\)/i);
    if (!match) return null;
    const parts = match[1].split(",").map((p) => parseFloat(p.trim()));
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  }

  function toHex(color) {
    if (!color) return "";
    if (color[3] < 1) {
      return "rgba(" + color[0] + ", " + color[1] + ", " + color[2] + ", " + Number(color[3].toFixed(2)) + ")";
    }
    return "#" + color.slice(0, 3).map((c) => Math.round(c).toString(16).padStart(2, "0")).join("").toUpperCase();
  }

  function luminance([r, g, b]) {
    const channel = (c) => {
      c /= 255;
      return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
  }

  function contrastRatio(a, b) {
    if (!a || !b) return null;
    const la = luminance(a);
    const lb = luminance(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  }

  function cssToken(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(() => true).catch(() => false);
    }
    try {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(area);
      return Promise.resolve(ok);
    } catch (e) {
      return Promise.resolve(false);
    }
  }

  function updateSwatches() {
    swatches.forEach((swatch) => {
      const name = swatch.dataset.copy;
      const fg = swatch.dataset.fg ? parseColor(cssToken(swatch.dataset.fg)) : null;
      const bg = swatch.dataset.bg ? parseColor(cssToken(swatch.dataset.bg)) : null;
      const color = parseColor(cssToken(name));
      const hexEl = $(".swatch-hex", swatch);
      const ratioEl = $("[data-ratio]", swatch);

      if (hexEl) hexEl.textContent = toHex(color) || name;
      if (!ratioEl) return;

      const ratio = contrastRatio(fg, bg);
      if (!ratio) {
        ratioEl.textContent = "基准";
        ratioEl.className = "ratio";
        ratioEl.removeAttribute("title");
        return;
      }
      ratioEl.textContent = ratio.toFixed(1) + ":1";
      ratioEl.className = "ratio";
      if (ratio >= 4.5) {
        ratioEl.classList.add("ok");
        ratioEl.title = "对比度 " + ratio.toFixed(1) + ":1，满足正文 4.5:1";
      } else if (ratio >= 3) {
        ratioEl.classList.add("large");
        ratioEl.title = "对比度 " + ratio.toFixed(1) + ":1，仅满足大字/图形 3:1";
      } else {
        ratioEl.classList.add("fail");
        ratioEl.title = "对比度 " + ratio.toFixed(1) + ":1，低于 4.5:1";
      }
    });
  }

  swatches.forEach((swatch) => {
    swatch.addEventListener("click", () => {
      const name = swatch.dataset.copy;
      const value = toHex(parseColor(cssToken(name))) || cssToken(name);
      copyText(value).then((ok) =>
        showToast(ok ? "已复制 " + name + " · " + value : "复制失败，请检查浏览器权限")
      );
    });
  });

  copyAllBtn?.addEventListener("click", () => {
    const lines = swatches.map((swatch) => {
      const name = swatch.dataset.copy;
      return name.replace(/^--/, "") + ": " + (toHex(parseColor(cssToken(name))) || cssToken(name));
    });
    copyText(lines.join("\n")).then((ok) =>
      showToast(ok ? "已复制 " + lines.length + " 个颜色令牌" : "复制失败，请检查浏览器权限")
    );
  });

  /* ---------- Icon grid ---------- */
  $$(".icon-tile").forEach((tile) => {
    tile.addEventListener("click", () => {
      const name = tile.dataset.icon;
      copyText(name).then((ok) => showToast(ok ? "已复制图标名：" + name : "图标名：" + name));
    });
  });

  /* ---------- Before/after demo controls ---------- */
  $$('[data-ba-switch]').forEach((input) => {
    input.addEventListener("change", () => {
      const state = input.closest(".ba-switch")?.querySelector(".ba-switch-state");
      if (state) state.textContent = input.checked ? "开" : "关";
      showToast(input.checked ? "已开启自动提醒（演示）" : "已关闭自动提醒（演示）");
    });
  });

  /* ---------- Hero: live data ---------- */
  const heroPrice = $("#heroPrice");
  const heroChange = $("#heroChange");
  const heroScore = $("#heroScore");
  const heroThreshold = $("#heroThreshold");
  const heroRegime = $("#heroRegime");
  const heroNews = $("#heroNews");
  const heroUpdated = $("#heroUpdated");
  const heroLive = $("#heroLive");
  const heroGauge = $("#heroGauge");
  const gaugeArc = $("#gaugeArc");
  const sparkLine = $("#sparkLine");
  const sparkArea = $("#sparkArea");
  const sparkEnd = $("#sparkEnd");
  const priceFormat = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const state = { price: null, points: [], side: "", score: 0 };

  function formatPrice(value) {
    return Number.isFinite(value) ? priceFormat.format(value) : "--";
  }

  function snapshotText() {
    return [
      "ETH/USDT 快照（演示页）",
      "价格 " + formatPrice(state.price),
      "信号 " + state.score.toFixed(1) + (state.side ? " · " + state.side : ""),
      "时间 " + new Date().toLocaleTimeString("zh-CN", { hour12: false }),
    ].join("\n");
  }

  function drawSpark(points) {
    if (!points || points.length < 2) return;
    const w = 520;
    const h = 120;
    const pad = 3;
    const min = Math.min.apply(null, points);
    const max = Math.max.apply(null, points);
    const range = max - min || 1;
    const step = (w - pad * 2) / (points.length - 1);
    let line = "";
    points.forEach((value, index) => {
      const x = pad + index * step;
      const y = h - pad - ((value - min) / range) * (h - pad * 2);
      line += (index === 0 ? "M" : "L") + x.toFixed(2) + " " + y.toFixed(2) + " ";
    });
    sparkLine.setAttribute("d", line.trim());
    sparkArea.setAttribute("d", line.trim() + " L" + (w - pad) + " " + h + " L" + pad + " " + h + " Z");
    sparkEnd.textContent = formatPrice(points[points.length - 1]);
  }

  function renderHero(payload) {
    const { health, series, signals, news } = payload;
    const price = (health && Number(health.price)) || (series && Number(series.price)) || null;
    if (Number.isFinite(price) && price > 0) {
      state.price = price;
      heroPrice.textContent = formatPrice(price);
    }

    const points = series && Array.isArray(series.points) ? series.points.filter((p) => Number.isFinite(p)) : [];
    if (points.length > 1) {
      state.points = points;
      drawSpark(points);
      const last = points[points.length - 1];
      const base = points.length >= 25 ? points[points.length - 25] : points[0];
      if (base) {
        const change = ((last - base) / base) * 100;
        const text = (change >= 0 ? "+" : "") + change.toFixed(2) + "%";
        const span = heroChange.firstElementChild;
        span.textContent = text;
        span.className = change >= 0 ? "up" : "down";
      }
    }

    const signal = signals && signals.signal;
    if (signal && Number.isFinite(Number(signal.score))) {
      const score = Number(signal.score);
      const side = String(signal.side || "").toUpperCase();
      state.score = score;
      state.side = side;
      const threshold = Number(signal.threshold);
      heroScore.textContent = Math.abs(score).toFixed(1);
      if (Number.isFinite(threshold)) heroThreshold.textContent = threshold.toFixed(1);
      const pct = Math.max(0, Math.min(1, Math.abs(score) / 100));
      gaugeArc.style.strokeDashoffset = String(314.16 * (1 - pct));
      gaugeArc.style.stroke = side === "LONG" ? "var(--up)" : side === "SHORT" ? "var(--down)" : "var(--signal)";
      const regime = signal.regime || {};
      const label = side === "LONG" ? "做多" : side === "SHORT" ? "做空" : "观望";
      heroRegime.textContent =
        label + (typeof regime.volatility === "string" && regime.volatility ? " · " + regime.volatility : "");
      heroGauge.setAttribute(
        "aria-label",
        "信号评分 " + Math.abs(score).toFixed(1) + "，状态" + label +
          (Number.isFinite(threshold) ? "，阈值 " + threshold.toFixed(1) : "")
      );
    }

    if (news && Number.isFinite(Number(news.count))) {
      heroNews.textContent = Number(news.count) + " 条";
    }

    const live = Boolean(health && health.ok);
    heroLive.classList.toggle("is-off", !live);
    heroLive.lastChild.textContent = live ? "实时" : "离线";
    heroUpdated.textContent = "更新于 " + new Date().toLocaleTimeString("zh-CN", { hour12: false });
  }

  async function getJson(url) {
    const response = await fetch(url, { cache: "no-store", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(url + " → " + response.status);
    return response.json();
  }

  let heroBusy = false;

  async function refreshHero(silent) {
    if (heroBusy) return;
    heroBusy = true;
    try {
      const [health, series, signals, news] = await Promise.all([
        getJson("/api/health").catch(() => null),
        getJson("/api/showcase/series?interval=1h&limit=96").catch(() => null),
        getJson("/api/signals").catch(() => null),
        getJson("/api/news/status").catch(() => null),
      ]);
      if (!health && !series && !signals && !news) throw new Error("no data");
      renderHero({ health, series, signals, news });
    } catch (error) {
      heroLive.classList.add("is-off");
      heroLive.lastChild.textContent = "离线";
      if (heroUpdated) heroUpdated.textContent = "未连接本机服务 · 按 R 重试";
      if (!silent) showToast("未能连接本机行情服务", "error");
    } finally {
      heroBusy = false;
    }
  }

  refreshHero();
  window.setInterval(() => {
    if (document.visibilityState === "visible") refreshHero(true);
  }, 20000);

  document.addEventListener("keydown", (event) => {
    if (event.key !== "r" && event.key !== "R") return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target;
    if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
    if (document.querySelector("dialog[open]")) return;
    refreshHero();
    showToast("已刷新本机数据");
  });

  /* ---------- init ---------- */
  setTheme(root.dataset.theme === "dark" ? "dark" : "light", false);
  if (!("inert" in HTMLElement.prototype)) {
    $$(".ba").forEach((panel) => {
      if (panel.getAttribute("aria-hidden") === "true") panel.setAttribute("tabindex", "-1");
    });
  }
})();