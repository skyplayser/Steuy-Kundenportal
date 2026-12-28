// Kundenportal: IBAN, Betrag und Verwendungszweck mit einem Klick kopieren.
(function () {
  "use strict";
  document.addEventListener("click", function (e) {
    const feld = e.target.closest ? e.target.closest("[data-kopieren]") : null;
    if (!feld || !navigator.clipboard) return;
    const text = feld.textContent.replace(/\s+€$/, "").trim();
    navigator.clipboard.writeText(text).then(function () {
      let hinweis = feld.parentNode.querySelector(".k-kopiert");
      if (!hinweis) {
        hinweis = document.createElement("span");
        hinweis.className = "k-kopiert";
        feld.parentNode.appendChild(hinweis);
      }
      hinweis.textContent = "kopiert";
      setTimeout(function () { hinweis.textContent = ""; }, 1500);
    });
  });
})();

// Unterschrift im Zeichenfeld: mit Finger, Stift oder Maus. Beim Absenden wandert das Bild
// als PNG in ein verstecktes Feld. Ohne Strich wird nichts mitgeschickt, der Server meldet es.
(function () {
  "use strict";
  document.querySelectorAll("[data-unterschrift]").forEach(function (rahmen) {
    const flaeche = rahmen.querySelector("canvas");
    const feld = rahmen.querySelector('input[name="unterschrift"]');
    const stift = flaeche.getContext("2d");
    let zeichnet = false;
    let gezeichnet = false;
    stift.lineWidth = 3;
    stift.lineCap = "round";
    stift.lineJoin = "round";
    stift.strokeStyle = "#10181c";

    function punkt(e) {
      const r = flaeche.getBoundingClientRect();
      return {
        x: (e.clientX - r.left) * (flaeche.width / r.width),
        y: (e.clientY - r.top) * (flaeche.height / r.height),
      };
    }
    flaeche.addEventListener("pointerdown", function (e) {
      zeichnet = true;
      flaeche.setPointerCapture(e.pointerId);
      const p = punkt(e);
      stift.beginPath();
      stift.moveTo(p.x, p.y);
      stift.lineTo(p.x + 0.1, p.y + 0.1);
      stift.stroke();
      gezeichnet = true;
      e.preventDefault();
    });
    flaeche.addEventListener("pointermove", function (e) {
      if (!zeichnet) return;
      const p = punkt(e);
      stift.lineTo(p.x, p.y);
      stift.stroke();
      e.preventDefault();
    });
    ["pointerup", "pointercancel", "pointerleave"].forEach(function (name) {
      flaeche.addEventListener(name, function () { zeichnet = false; });
    });
    const leeren = rahmen.querySelector("[data-unterschrift-leeren]");
    if (leeren) {
      leeren.addEventListener("click", function () {
        stift.clearRect(0, 0, flaeche.width, flaeche.height);
        gezeichnet = false;
        feld.value = "";
      });
    }
    // Manche Browser verfremden Zeichenfelder zum Schutz vor Wiedererkennung: Ein leeres Feld
    // liest sich dann nicht leer zurück, und die Unterschrift käme als Rauschen an. Das lässt
    // sich hier erkennen, bevor jemand unterschreibt.
    function verfremdet() {
      try {
        const probe = stift.getImageData(0, 0, 16, 16).data;
        for (let i = 0; i < probe.length; i += 1) {
          if (probe[i] !== 0) return true;
        }
      } catch (fehler) {
        return true;
      }
      return false;
    }
    const hinweis = rahmen.querySelector("[data-unterschrift-hinweis]");
    function zeige(text) {
      if (!hinweis) return;
      hinweis.textContent = text;
      hinweis.hidden = !text;
    }
    if (verfremdet()) {
      zeige("Ihr Browser verfremdet Zeichenfelder (Schutz vor Wiedererkennung). Bitte schalten " +
        "Sie diesen Schutz für diese Seite aus oder nehmen Sie einen anderen Browser, sonst " +
        "kommt die Unterschrift nicht lesbar an.");
    }
    const formular = rahmen.closest("form");
    formular.addEventListener("submit", function (e) {
      const annehmen = !e.submitter || e.submitter.value !== "ablehnen";
      feld.value = gezeichnet && annehmen ? flaeche.toDataURL("image/png") : "";
      // Das ganze Formular darf 256 kB groß sein, und die Unterschrift wird darin noch einmal
      // länger kodiert: Was hier durchgeht, kommt auch an.
      if (feld.value.length > 160000) {
        e.preventDefault();
        feld.value = "";
        zeige("Die Unterschrift ist zu groß geworden. Bitte tippen Sie auf „Neu“ und " +
          "unterschreiben Sie mit weniger Strichen.");
      }
    });
  });
})();

// Guilloche hinter der Bühne: feine, verwobene Linien wie auf Wertpapieren, in der Farbe der
// Firma. Reiner Schmuck. Wer weniger Bewegung wünscht, bekommt ein stehendes Bild.
(function () {
  "use strict";
  const flaeche = document.querySelector("[data-guilloche]");
  const stift = flaeche && flaeche.getContext && flaeche.getContext("2d");
  if (!stift) return;
  const farbe = getComputedStyle(document.documentElement).getPropertyValue("--m-hell").trim() || "255 255 255";
  const ruhig = window.matchMedia("(prefers-reduced-motion: reduce)");
  const LINIEN = 46;
  let breite = 0, hoehe = 0, sichtbar = true, wartet = false, zuletzt = 0;
  let maus = 0, ziel = 0;

  function messen() {
    const r = flaeche.getBoundingClientRect();
    const dichte = Math.min(window.devicePixelRatio || 1, 1.5);
    breite = r.width;
    hoehe = r.height;
    flaeche.width = Math.round(breite * dichte);
    flaeche.height = Math.round(hoehe * dichte);
    stift.setTransform(dichte, 0, 0, dichte, 0, 0);
  }

  function malen(zeit) {
    const t = zeit / 1000;
    stift.clearRect(0, 0, breite, hoehe);
    // Links steht der Text: Dort bleiben die Linien blass
    const verlauf = stift.createLinearGradient(0, 0, breite, 0);
    verlauf.addColorStop(0, "rgb(" + farbe + " / 0.05)");
    verlauf.addColorStop(0.45, "rgb(" + farbe + " / 0.13)");
    verlauf.addColorStop(1, "rgb(" + farbe + " / 0.38)");
    stift.strokeStyle = verlauf;
    stift.lineWidth = 0.9;
    const mitte = hoehe * 0.55;
    const hub = Math.min(hoehe * 0.42, 420);
    const schritt = Math.max(8, breite / 220);
    for (let i = 0; i < LINIEN; i += 1) {
      const p = (i / LINIEN) * Math.PI * 2;
      stift.beginPath();
      for (let x = -schritt; x <= breite + schritt; x += schritt) {
        const u = x / 1400;
        const huelle = 0.35 + 0.65 * Math.pow(Math.sin(u * 2.1 + 0.4 + t * 0.03), 2);
        const y = mitte
          + hub * huelle * Math.sin(u * 5.2 + p + t * 0.07) * (0.72 + 0.28 * Math.cos(u * 3 - p))
          + hub * 0.16 * Math.sin(u * 13 - p * 2 - t * 0.05)
          - (x - breite / 2) * 0.09 + maus * 18 * Math.sin(p);
        if (x < 0) stift.moveTo(x, y); else stift.lineTo(x, y);
      }
      stift.stroke();
    }
  }

  function takt(zeit) {
    wartet = false;
    if (ruhig.matches || !sichtbar) return;
    if (zeit - zuletzt > 32) { // rund 30 Bilder je Sekunde reichen und schonen den Akku
      zuletzt = zeit;
      maus += (ziel - maus) * 0.05;
      malen(zeit);
    }
    weiter();
  }
  function weiter() {
    if (!wartet) { wartet = true; requestAnimationFrame(takt); }
  }
  function neu() { messen(); malen(zuletzt); weiter(); }

  if (window.ResizeObserver) new ResizeObserver(neu).observe(flaeche); else neu();
  if (window.IntersectionObserver) {
    new IntersectionObserver(function (e) { sichtbar = e[0].isIntersecting; if (sichtbar) weiter(); }).observe(flaeche);
  }
  if (ruhig.addEventListener) ruhig.addEventListener("change", neu);
  window.addEventListener("pointermove", function (e) { ziel = (e.clientY / window.innerHeight) * 2 - 1; }, { passive: true });
})();

// Der Papierstapel auf der Startseite neigt sich leicht zur Maus.
(function () {
  "use strict";
  const stapel = document.querySelector("[data-neigen]");
  if (!stapel || !window.matchMedia("(hover: hover) and (prefers-reduced-motion: no-preference)").matches) return;
  window.addEventListener("pointermove", function (e) {
    stapel.style.setProperty("--nx", ((e.clientX / window.innerWidth) * 2 - 1).toFixed(3));
    stapel.style.setProperty("--ny", ((e.clientY / window.innerHeight) * 2 - 1).toFixed(3));
  }, { passive: true });
})();
