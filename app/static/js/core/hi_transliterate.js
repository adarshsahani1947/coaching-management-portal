/* ============================================================================
   Offline English -> Hindi (Devanagari) Phonetic Transliterator
   (`static/js/core/hi_transliterate.js`)
   - Zero network calls, works completely offline on PythonAnywhere / local.
   - Auto-fills linked Hindi inputs as the user types English names / villages.
   - Respects manual user edits (never overwrites once edited by hand).
   - Supports refresh button: `data-auto-hi-refresh="srcId:dstId"`.
   ============================================================================ */
(function () {
  'use strict';

  var WORD_DICT = {
    kumar: 'कुमार', kumari: 'कुमारी', devi: 'देवी', singh: 'सिंह', sharma: 'शर्मा',
    verma: 'वर्मा', gupta: 'गुप्ता', prasad: 'प्रसाद', yadav: 'यादव', mandal: 'मंडल',
    mahto: 'महतो', sahani: 'सहनी', sahni: 'सहनी', raj: 'राज', rani: 'रानी',
    ram: 'राम', shyam: 'श्याम', rohit: 'रोहित', adarsh: 'आदर्श', amit: 'अमित',
    ankit: 'अंकित', anjali: 'अंजलि', aarav: 'आरव', arjun: 'अर्जुन', ayush: 'आयुष',
    deepak: 'दीपक', dinesh: 'दिनेश', gaurav: 'गौरव', harsh: 'हर्ष', karan: 'करण',
    komal: 'कोमल', krishna: 'कृष्ण', lakshmi: 'लक्ष्मी', manish: 'मनीष', manoj: 'मनोज',
    meera: 'मीरा', mohan: 'मोहन', mukesh: 'मुकेश', neha: 'नेहा', nikhil: 'निखिल',
    nisha: 'निशा', nitish: 'नीतीश', pankaj: 'पंकज', pooja: 'पूजा', puja: 'पूजा',
    pradeep: 'प्रदीप', prakash: 'प्रकाश', priya: 'प्रिया', rahul: 'राहुल', rajesh: 'राजेश',
    ramesh: 'रमेश', rakesh: 'राकेश', ravi: 'रवि', ritu: 'ऋतु', roshan: 'रोशन',
    sachin: 'सचिन', sandeep: 'संदीप', sanjay: 'संजय', santosh: 'संतोष', saurabh: 'सौरभ',
    shivam: 'शिवम', shiv: 'शिव', simran: 'सिमरन', sneha: 'स्नेहा', sonam: 'सोनम',
    sonal: 'सोनल', sonu: 'सोनू', sunil: 'सुनील', sunita: 'सुनीता', suraj: 'सूरज',
    suresh: 'सुरेश', uday: 'उदय', vijay: 'विजय', vikas: 'विकास', vikash: 'विकाश',
    vinay: 'विनय', vinod: 'विनोद', vivek: 'विवेक', vishal: 'विशाल', mohammad: 'मोहम्मद',
    md: 'मो.', ali: 'अली', khan: 'खान', ansari: 'अंसारी', alam: 'आलम',
    banwaripur: 'बनवारीपुर', begusarai: 'बेगूसराय', teghra: 'तेघड़ा', patna: 'पटना',
    gaya: 'गया', bihar: 'बिहार', india: 'भारत', bharat: 'भारत', bachhwara: 'बछवाड़ा',
    bhagwanpur: 'भगवानपुर', mansoorchak: 'मंसूरचक', muzaffarpur: 'मुजफ्फरपुर',
    darbhanga: 'दरभंगा', samastipur: 'समस्तीपुर', barauni: 'बरौनी', village: 'ग्राम',
    ward: 'वार्ड', post: 'पोस्ट', road: 'रोड', nagar: 'नगर', chowk: 'चौक',
    tola: 'टोला', bazar: 'बाज़ार', pur: 'पुर', ganj: 'गंज', bad: 'बाद',
    shri: 'श्री', smt: 'श्रीमती', dr: 'डॉ.', sir: 'सर',
    male: 'पुरुष', female: 'महिला', other: 'अन्य'
  };

  var CONSONANTS = [
    ['ksh', 'क्ष'], ['gya', 'ज्ञ'], ['gy', 'ज्ञ'], ['tr', 'त्र'], ['sh', 'श'],
    ['chh', 'छ'], ['ch', 'च'], ['kh', 'ख'], ['gh', 'घ'], ['jh', 'झ'],
    ['th', 'थ'], ['dh', 'ध'], ['ph', 'फ'], ['bh', 'भ'], ['ng', 'ङ'],
    ['ny', 'ञ'], ['k', 'क'], ['g', 'ग'], ['c', 'क'], ['j', 'ज'],
    ['t', 'त'], ['d', 'द'], ['n', 'न'], ['p', 'प'], ['f', 'फ'],
    ['b', 'ब'], ['m', 'म'], ['y', 'य'], ['r', 'र'], ['l', 'ल'],
    ['v', 'व'], ['w', 'व'], ['s', 'स'], ['h', 'ह'], ['z', 'ज़'], ['q', 'क'], ['x', 'क्स']
  ];

  var VOWELS_IND = [
    ['aa', 'आ'], ['ai', 'ऐ'], ['au', 'औ'], ['ee', 'ई'], ['oo', 'ऊ'],
    ['ou', 'औ'], ['ei', 'ई'], ['a', 'अ'], ['i', 'इ'], ['u', 'उ'], ['e', 'ए'], ['o', 'ओ']
  ];

  var MATRAS = [
    ['aa', 'ा'], ['ai', 'ै'], ['au', 'ौ'], ['ee', 'ी'], ['oo', 'ू'],
    ['ou', 'ौ'], ['ei', 'ी'], ['a', ''], ['i', 'ि'], ['u', 'ु'], ['e', 'े'], ['o', 'ो']
  ];

  function transliterateWord(word) {
    if (!word) return '';
    if (/[\u0900-\u097F]/.test(word)) return word;
    if (/^\d+$/.test(word)) return word;
    var low = word.toLowerCase();
    var clean = low.replace(/[^a-z]/g, '');
    if (clean && WORD_DICT[clean]) {
      return low.replace(clean, WORD_DICT[clean]);
    }
    var out = '';
    var i = 0;
    var len = low.length;
    while (i < len) {
      var ch = low[i];
      if (!/[a-z]/.test(ch)) {
        out += word[i];
        i++;
        continue;
      }
      var matchedCons = null;
      for (var ci = 0; ci < CONSONANTS.length; ci++) {
        var pat = CONSONANTS[ci][0];
        if (low.slice(i, i + pat.length) === pat) {
          matchedCons = CONSONANTS[ci];
          break;
        }
      }
      if (matchedCons) {
        out += matchedCons[1];
        i += matchedCons[0].length;
        var matchedMatra = null;
        for (var mi = 0; mi < MATRAS.length; mi++) {
          var mp = MATRAS[mi][0];
          if (low.slice(i, i + mp.length) === mp) {
            matchedMatra = MATRAS[mi];
            break;
          }
        }
        if (matchedMatra) {
          out += matchedMatra[1];
          i += matchedMatra[0].length;
        } else if (i < len && /[a-z]/.test(low[i])) {
          out += '्';
        }
        continue;
      }
      var matchedV = null;
      for (var vi = 0; vi < VOWELS_IND.length; vi++) {
        var vp = VOWELS_IND[vi][0];
        if (low.slice(i, i + vp.length) === vp) {
          matchedV = VOWELS_IND[vi];
          break;
        }
      }
      if (matchedV) {
        out += matchedV[1];
        i += matchedV[0].length;
      } else {
        out += word[i];
        i++;
      }
    }
    return out;
  }

  function transliterateText(text) {
    return String(text || '')
      .split(/(\s+)/)
      .map(function (tok) { return /^\s+$/.test(tok) ? tok : transliterateWord(tok); })
      .join('');
  }

  function bindAutoHindi() {
      // Auto-link standard postal address village field -> Hindi address input if present
      var addrEn = document.getElementById('addrLine');
      if (addrEn && !addrEn.getAttribute('data-auto-hi-target')) {
        var addrCandidates = ['regStuAddrHi', 'admStuAddrHi', 'tchrStuAddrHi', 'regTchrAddrHi', 'admFacAddrHi'];
        for (var ai = 0; ai < addrCandidates.length; ai++) {
          if (document.getElementById(addrCandidates[ai])) {
            addrEn.setAttribute('data-auto-hi-target', addrCandidates[ai]);
            break;
          }
        }
      }

      document.querySelectorAll('[data-auto-hi-target]').forEach(function (src) {
      if (src.dataset.hiBound === '1') return;
      src.dataset.hiBound = '1';
      var dstId = src.getAttribute('data-auto-hi-target');
      var dst = document.getElementById(dstId);
      if (!dst) return;
      if (dst.value && dst.value.trim()) dst.dataset.manualEdited = '1';

      dst.addEventListener('input', function () {
        dst.dataset.manualEdited = dst.value.trim() ? '1' : '';
      });

      src.addEventListener('input', function () {
        if (dst.dataset.manualEdited === '1') return;
        dst.value = transliterateText(src.value);
      });
    });

    document.querySelectorAll('[data-auto-hi-refresh]').forEach(function (btn) {
      if (btn.dataset.hiBtnBound === '1') return;
      btn.dataset.hiBtnBound = '1';
      btn.addEventListener('click', function () {
        var pair = (btn.getAttribute('data-auto-hi-refresh') || '').split(':');
        if (pair.length !== 2) return;
        var src = document.getElementById(pair[0]);
        var dst = document.getElementById(pair[1]);
        if (!src || !dst) return;
        dst.dataset.manualEdited = '';
        dst.value = transliterateText(src.value);
        dst.focus();
      });
    });
  }

  window.CMPTranslit = { toHindi: transliterateText, word: transliterateWord, bind: bindAutoHindi };
  document.addEventListener('DOMContentLoaded', bindAutoHindi);
})();
