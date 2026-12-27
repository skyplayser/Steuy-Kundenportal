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
