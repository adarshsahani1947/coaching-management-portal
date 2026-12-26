/* ==========================================================================
   Coaching Management Portal — Cascading Global & India/Bihar/Begusarai/Teghra Address
   (`static/js/address.js`)
   - Pre-fills India -> Bihar -> Begusarai -> Teghra (fully editable)
   - State change updates District dropdown strictly for that State
   - Bihar District displays Subdivision dropdown
   - Teghra Subdivision displays Blocks, Teghra-area Police Stations, & Post Office suggestions
   - Enforces Village >= 3 non-space characters & India PIN Code = exact 6 numeric digits
   ========================================================================== */

(function () {
  "use strict";

  function populateSelect(sel, list, currentVal, placeholderText) {
    sel.innerHTML = "";
    var opt0 = document.createElement("option");
    opt0.value = "";
    opt0.textContent = placeholderText || "-- Select --";
    sel.appendChild(opt0);

    var matched = "";
    (list || []).forEach(function (item) {
      var o = document.createElement("option");
      o.value = item;
      o.textContent = item;
      sel.appendChild(o);
      if (currentVal && item.toLowerCase() === currentVal.toLowerCase()) {
        matched = item;
      }
    });
    if (currentVal && !matched) {
      var custom = document.createElement("option");
      custom.value = currentVal;
      custom.textContent = currentVal;
      sel.appendChild(custom);
      matched = currentVal;
    }
    sel.value = matched;
    return matched;
  }

  function bindCascadingAddress(box) {
    if (!box || box.dataset.asAddrBound === "1") return;
    box.dataset.asAddrBound = "1";

    var geo = { defaults: { country: "India", state: "Bihar", district: "Begusarai", subdivision: "Teghra" }, state_districts: {}, bihar_subdivisions: {}, subdivision_details: {} };
    var jsonScript = box.querySelector(".as-geo-data");
    if (jsonScript) {
      try { geo = JSON.parse(jsonScript.textContent || "{}"); } catch (_e) {}
    }

    var countrySel = box.querySelector(".as-country-sel");
    var countryOther = box.querySelector(".as-country-other");
    var countryReal = box.querySelector(".as-country-real");

    var stateSel = box.querySelector(".as-state-sel");
    var stateText = box.querySelector(".as-state-text");
    var stateReal = box.querySelector(".as-state-real");

    var distSel = box.querySelector(".as-district-sel");
    var distText = box.querySelector(".as-district-text");
    var distReal = box.querySelector(".as-district-real");

    var subWrap = box.querySelector(".as-subdivision-wrap");
    var subSel = box.querySelector(".as-subdiv-sel");
    var subText = box.querySelector(".as-subdiv-text");
    var subReal = box.querySelector(".as-subdiv-real");

    var blkSel = box.querySelector(".as-block-sel");
    var blkText = box.querySelector(".as-block-text");
    var blkReal = box.querySelector(".as-block-real");

    var psSel = box.querySelector(".as-ps-sel");
    var psText = box.querySelector(".as-ps-text");
    var psReal = box.querySelector(".as-ps-real");

    var poInput = box.querySelector(".as-po-input");
    var poDatalist = box.querySelector(".as-po-datalist");

    var villageInput = box.querySelector(".as-village-input");
    var villageHelper = box.querySelector(".as-village-helper");
    var pinInput = box.querySelector(".as-pin-input");
    var pinHelper = box.querySelector(".as-pin-helper");

    function isIndia() {
      return ((countryReal ? countryReal.value : "") || "").trim().toLowerCase() === "india";
    }

    function syncSubdivisionDetails(preserveExisting) {
      var subdiv = ((subReal ? subReal.value : "") || "").trim();
      var det = (geo.subdivision_details || {})[subdiv] || null;
      var curBlk = preserveExisting ? ((blkReal ? blkReal.value : "") || "").trim() : "";
      var curPs = preserveExisting ? ((psReal ? psReal.value : "") || "").trim() : "";

      if (det && det.blocks && det.blocks.length && blkSel && blkText) {
        blkSel.style.display = "";
        blkText.style.display = "none";
        var mBlk = populateSelect(blkSel, det.blocks, curBlk, "-- Select Block (" + subdiv + ") --");
        if (blkReal) blkReal.value = mBlk;
      } else if (blkSel && blkText) {
        blkSel.style.display = "none";
        blkText.style.display = "block";
        blkText.value = curBlk;
        if (blkReal) blkReal.value = curBlk;
      }

      if (det && det.police_stations && det.police_stations.length && psSel && psText) {
        psSel.style.display = "";
        psText.style.display = "none";
        var mPs = populateSelect(psSel, det.police_stations, curPs, "-- Select Police Station (" + subdiv + ") --");
        if (psReal) psReal.value = mPs;
      } else if (psSel && psText) {
        psSel.style.display = "none";
        psText.style.display = "block";
        psText.value = curPs;
        if (psReal) psReal.value = curPs;
      }

      if (poDatalist) {
        poDatalist.innerHTML = "";
        var pos = (det && det.post_offices) ? det.post_offices : [];
        pos.forEach(function (po) {
          var o = document.createElement("option");
          o.value = po;
          poDatalist.appendChild(o);
        });
      }
    }

    function syncSubdivision(preserveExisting) {
      var st = ((stateReal ? stateReal.value : "") || "").trim();
      var dist = ((distReal ? distReal.value : "") || "").trim();
      var curSub = preserveExisting ? ((subReal ? subReal.value : "") || "").trim() : "";
      var isBihar = isIndia() && st.toLowerCase() === "bihar";
      var subdivs = isBihar ? ((geo.bihar_subdivisions || {})[dist] || []) : [];

      if (subWrap) {
        subWrap.style.display = isBihar ? "flex" : "none";
      }
      if (isBihar && subdivs.length && subSel && subText) {
        subSel.style.display = "";
        subText.style.display = "none";
        if (!curSub && dist.toLowerCase() === "begusarai") curSub = "Teghra";
        var mSub = populateSelect(subSel, subdivs, curSub, "-- Select Subdivision --");
        if (subReal) subReal.value = mSub;
      } else if (isBihar && subSel && subText) {
        subSel.style.display = "none";
        subText.style.display = "block";
        subText.value = curSub;
        if (subReal) subReal.value = curSub;
      } else {
        if (subReal) subReal.value = "";
        if (subText) subText.value = "";
      }
      syncSubdivisionDetails(preserveExisting);
    }

    function syncDistrict(preserveExisting) {
      var st = ((stateReal ? stateReal.value : "") || "").trim();
      var curDist = preserveExisting ? ((distReal ? distReal.value : "") || "").trim() : "";
      var districts = isIndia() ? ((geo.state_districts || {})[st] || []) : [];

      if (isIndia() && districts.length && distSel && distText) {
        distSel.style.display = "";
        distText.style.display = "none";
        var mDist = populateSelect(distSel, districts, curDist, "-- Select District (" + st + ") --");
        if (distReal) distReal.value = mDist;
      } else if (distSel && distText) {
        distSel.style.display = "none";
        distText.style.display = "block";
        distText.value = curDist;
        if (distReal) distReal.value = curDist;
      }
      syncSubdivision(preserveExisting);
    }

    function syncState(preserveExisting) {
      if (!stateReal) return;
      if (isIndia() && stateSel) {
        stateSel.style.display = "";
        if (stateText) stateText.style.display = "none";
        var cur = (stateReal.value || "").trim();
        if (cur) {
          var hit = Array.from(stateSel.options).find(function (o) { return o.value.toLowerCase() === cur.toLowerCase(); });
          if (hit) stateSel.value = hit.value;
        }
        stateReal.value = stateSel.value || "";
      } else {
        if (stateSel) stateSel.style.display = "none";
        if (stateText) {
          stateText.style.display = "block";
          if (preserveExisting && !stateText.value && stateReal.value) stateText.value = stateReal.value;
          stateReal.value = stateText.value.trim();
        }
      }
      syncDistrict(preserveExisting);
      validatePin();
    }

    function syncCountry(preserveExisting) {
      if (!countrySel || !countryReal) return;
      if (countrySel.value === "Other") {
        if (countryOther) countryOther.style.display = "block";
        countryReal.value = (countryOther ? countryOther.value : "").trim() || "Other";
      } else {
        if (countryOther) {
          countryOther.style.display = "none";
          countryOther.value = "";
        }
        countryReal.value = countrySel.value || "India";
      }
      syncState(preserveExisting);
    }

    function validateVillage() {
      if (!villageInput || !villageHelper) return;
      var raw = villageInput.value || "";
      var nonSpace = raw.replace(/\s+/g, "");
      if (!raw.length) {
        villageHelper.style.display = "none";
        villageInput.setCustomValidity("");
        return;
      }
      if (nonSpace.length < 3) {
        villageHelper.style.display = "inline-flex";
        villageHelper.className = "as-field-helper as-mobile-preview is-error";
        villageHelper.textContent = "⚠ Village/Locality cannot be blank or spaces; enter at least 3 characters.";
        villageInput.setCustomValidity("Village / Locality must contain at least 3 non-space characters.");
      } else {
        villageHelper.style.display = "none";
        villageInput.setCustomValidity("");
      }
    }

    function validatePin() {
      if (!pinInput || !pinHelper) return;
      if (isIndia()) {
        var d = (pinInput.value || "").replace(/\D/g, "").slice(0, 6);
        if (pinInput.value !== d) pinInput.value = d;
        pinInput.setAttribute("maxlength", "6");
        if (!d.length) {
          pinHelper.style.display = "none";
          pinInput.setCustomValidity("");
        } else if (d.length !== 6) {
          pinHelper.style.display = "inline-flex";
          pinHelper.className = "as-field-helper as-mobile-preview is-error";
          pinHelper.textContent = "⚠ PIN Code must be exact 6 numeric digits (" + d.length + "/6).";
          pinInput.setCustomValidity("PIN Code must be exact 6 numeric digits.");
        } else {
          pinHelper.style.display = "inline-flex";
          pinHelper.className = "as-field-helper as-mobile-preview";
          pinHelper.textContent = "✓ Valid 6-digit PIN: " + d;
          pinInput.setCustomValidity("");
        }
      } else {
        pinInput.setAttribute("maxlength", "12");
        pinHelper.style.display = "none";
        pinInput.setCustomValidity("");
      }
    }

    if (countrySel) countrySel.addEventListener("change", function () { syncCountry(false); });
    if (countryOther) countryOther.addEventListener("input", function () { syncCountry(false); });
    if (stateSel) stateSel.addEventListener("change", function () { stateReal.value = stateSel.value; syncDistrict(false); });
    if (stateText) stateText.addEventListener("input", function () { stateReal.value = stateText.value.trim(); syncDistrict(false); });
    if (distSel) distSel.addEventListener("change", function () { distReal.value = distSel.value; syncSubdivision(false); });
    if (distText) distText.addEventListener("input", function () { distReal.value = distText.value.trim(); syncSubdivision(false); });
    if (subSel) subSel.addEventListener("change", function () { subReal.value = subSel.value; syncSubdivisionDetails(false); });
    if (subText) subText.addEventListener("input", function () { subReal.value = subText.value.trim(); syncSubdivisionDetails(false); });
    if (blkSel) blkSel.addEventListener("change", function () { blkReal.value = blkSel.value; });
    if (blkText) blkText.addEventListener("input", function () { blkReal.value = blkText.value.trim(); });
    if (psSel) psSel.addEventListener("change", function () { psReal.value = psSel.value; });
    if (psText) psText.addEventListener("input", function () { psReal.value = psText.value.trim(); });
    if (villageInput) {
      villageInput.addEventListener("input", validateVillage);
      villageInput.addEventListener("blur", validateVillage);
    }
    if (pinInput) {
      pinInput.addEventListener("input", validatePin);
      pinInput.addEventListener("blur", validatePin);
    }

    // Initialize from data attributes (defaults to India -> Bihar -> Begusarai -> Teghra)
    var initCountry = (box.dataset.initCountry || "India").trim();
    if (countrySel) {
      var mC = Array.from(countrySel.options).find(function (o) { return o.value.toLowerCase() === initCountry.toLowerCase(); });
      if (mC) countrySel.value = mC.value;
      else if (initCountry) { countrySel.value = "Other"; if (countryOther) countryOther.value = initCountry; }
    }
    if (stateReal) stateReal.value = (box.dataset.initState || "").trim();
    if (distReal) distReal.value = (box.dataset.initDistrict || "").trim();
    if (subReal) subReal.value = (box.dataset.initSubdivision || "").trim();
    if (blkReal) blkReal.value = (box.dataset.initBlock || "").trim();
    if (psReal) psReal.value = (box.dataset.initPs || "").trim();
    if (poInput && !poInput.value && box.dataset.initPo) poInput.value = box.dataset.initPo;

    syncCountry(true);
    validateVillage();
    validatePin();
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-as-address]").forEach(bindCascadingAddress);
  });
})();
