/* ============================================================================
   Offline, CSP-Safe Mathematical Expression Renderer (`js/components/math_render.js`)
   - Escapes all HTML FIRST so untrusted text can never inject markup.
   - Converts $...$ inline and $$...$$ display LaTeX expressions into clean HTML:
     \frac{a}{b}, \sqrt[n]{x}, \sqrt{x}, ^{...}, _{...}, \overline{...}, \text{...},
     Greek letters & mathematical symbols (\pi, \theta, \alpha, \beta, \gamma, \Delta,
     \pm, \times, \div, \le, \ge, \neq, \approx, \infty, \deg, \sum, \int, \lim, \cdot).
   ============================================================================ */
(function () {
  'use strict';

  function escapeHtml(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  var SYMBOL_MAP = {
    '\\alpha': 'α', '\\beta': 'β', '\\gamma': 'γ', '\\delta': 'δ',
    '\\Delta': 'Δ', '\\epsilon': 'ε', '\\theta': 'θ', '\\Theta': 'Θ',
    '\\lambda': 'λ', '\\mu': 'μ', '\\pi': 'π', '\\sigma': 'σ',
    '\\Sigma': 'Σ', '\\phi': 'φ', '\\omega': 'ω', '\\Omega': 'Ω',
    '\\pm': '±', '\\mp': '∓', '\\times': '×', '\\div': '÷', '\\cdot': '·',
    '\\leq': '≤', '\\le': '≤', '\\geq': '≥', '\\ge': '≥',
    '\\neq': '≠', '\\ne': '≠', '\\approx': '≈', '\\equiv': '≡',
    '\\infty': '∞', '\\deg': '°', '\\circ': '°', '\\angle': '∠',
    '\\triangle': '△', '\\perp': '⊥', '\\parallel': '∥', '\\sim': '∼',
    '\\therefore': '∴', '\\because': '∵', '\\in': '∈', '\\notin': '∉',
    '\\subset': '⊂', '\\cup': '∪', '\\cap': '∩',
    '\\rightarrow': '→', '\\to': '→', '\\Rightarrow': '⇒', '\\implies': '⇒', '\\Leftarrow': '⇐',
    '\\leftrightarrow': '↔', '\\Leftrightarrow': '⇔', '\\iff': '⇔',
    '\\dots': '…', '\\ldots': '…', '\\cdots': '⋯', '\\vdots': '⋮',
    '\\degree': '°', '\\rupee': '₹',
    '\\sum': '∑', '\\prod': '∏', '\\int': '∫', '\\partial': '∂',
    '\\sqrt': '√', '\\%': '%', '\\left': '', '\\right': '',
    '\\,': ' ', '\\;': ' ', '\\quad': '  ', '\\qquad': '    ', '\\ ': ' '
  };

  function readBraced(str, startIdx) {
    if (startIdx >= str.length || str[startIdx] !== '{') return null;
    var depth = 0;
    for (var i = startIdx; i < str.length; i++) {
      if (str[i] === '{') depth++;
      else if (str[i] === '}') {
        depth--;
        if (depth === 0) {
          return { content: str.slice(startIdx + 1, i), end: i + 1 };
        }
      }
    }
    return null;
  }

  function convertLatex(raw, depth) {
    var d = depth || 0;
    if (d > 20) return escapeHtml(raw);
    var s = String(raw || '');
    var out = '';
    var i = 0;
    while (i < s.length) {
      if (s.startsWith('\\frac', i)) {
        var j = i + 5;
        while (j < s.length && s[j] === ' ') j++;
        var num = readBraced(s, j);
        if (num) {
          var k = num.end;
          while (k < s.length && s[k] === ' ') k++;
          var den = readBraced(s, k);
          if (den) {
            out += '<span class="cmp-math-frac"><span class="cmp-math-num">' +
              convertLatex(num.content, d + 1) + '</span><span class="cmp-math-den">' +
              convertLatex(den.content, d + 1) + '</span></span>';
            i = den.end;
            continue;
          }
        }
      }
      if (s.startsWith('\\sqrt', i)) {
        var sj = i + 5;
        var rootIdx = '';
        if (sj < s.length && s[sj] === '[') {
          var closeBr = s.indexOf(']', sj);
          if (closeBr !== -1) {
            rootIdx = '<sup>' + convertLatex(s.slice(sj + 1, closeBr), d + 1) + '</sup>';
            sj = closeBr + 1;
          }
        }
        while (sj < s.length && s[sj] === ' ') sj++;
        var rad = readBraced(s, sj);
        if (rad) {
          out += '<span class="cmp-math-sqrt">' + rootIdx +
            '<span class="cmp-math-rad">√</span><span class="cmp-math-over">' +
            convertLatex(rad.content, d + 1) + '</span></span>';
          i = rad.end;
          continue;
        }
      }
      if (s.startsWith('\\overline', i)) {
        var ob = readBraced(s, i + 9);
        if (ob) {
          out += '<span class="cmp-math-overline">' + convertLatex(ob.content, d + 1) + '</span>';
          i = ob.end;
          continue;
        }
      }
      if (s.startsWith('\\text', i) || s.startsWith('\\mathrm', i) || s.startsWith('\\mathbf', i) || s.startsWith('\\textbf', i)) {
        var cmdLen = s.startsWith('\\text', i) && !s.startsWith('\\textbf', i) ? 5 : 7;
        var isBoldCmd = s.startsWith('\\mathbf', i) || s.startsWith('\\textbf', i);
        var tb = readBraced(s, i + cmdLen);
        if (tb) {
          out += isBoldCmd
            ? ('<strong class="cmp-math-text">' + escapeHtml(tb.content) + '</strong>')
            : ('<span class="cmp-math-text">' + escapeHtml(tb.content) + '</span>');
          i = tb.end;
          continue;
        }
      }
      if (s.startsWith('\\lim', i)) {
        out += '<span class="cmp-math-op">lim</span>';
        i += 4;
        continue;
      }
      if (s[i] === '^' || s[i] === '_') {
        var tag = s[i] === '^' ? 'sup' : 'sub';
        var ni = i + 1;
        if (ni < s.length && s[ni] === '{') {
          var grp = readBraced(s, ni);
          if (grp) {
            out += '<' + tag + '>' + convertLatex(grp.content, d + 1) + '</' + tag + '>';
            i = grp.end;
            continue;
          }
        } else if (ni < s.length) {
          var ch = s[ni];
          if (ch === '\\') {
            var m = s.slice(ni).match(/^\\[A-Za-z]+/);
            if (m && SYMBOL_MAP[m[0]] !== undefined) {
              out += '<' + tag + '>' + SYMBOL_MAP[m[0]] + '</' + tag + '>';
              i = ni + m[0].length;
              continue;
            }
          }
          out += '<' + tag + '>' + escapeHtml(ch) + '</' + tag + '>';
          i = ni + 1;
          continue;
        }
      }
      if (s[i] === '\\') {
        var cmdMatch = s.slice(i).match(/^\\[A-Za-z%,;]+/);
        if (cmdMatch) {
          var cmd = cmdMatch[0];
          // Handle 2-char symbol escapes like \%
          if (SYMBOL_MAP[cmd] !== undefined) {
            out += SYMBOL_MAP[cmd];
            i += cmd.length;
            continue;
          }
          var shortCmd = cmd.slice(0, 2);
          if (SYMBOL_MAP[shortCmd] !== undefined) {
            out += SYMBOL_MAP[shortCmd];
            i += 2;
            continue;
          }
          out += escapeHtml(cmd.slice(1));
          i += cmd.length;
          continue;
        }
      }
      if (s[i] === '{' || s[i] === '}') {
        i++;
        continue;
      }
      out += escapeHtml(s[i]);
      i++;
    }
    return out;
  }

  function renderToHtml(rawText, forceMath) {
    var txt = String(rawText || '');
    if (!txt) return '';
    // If explicitly marked math with no delimiters, render full string
    if (forceMath && txt.indexOf('$') === -1 && txt.indexOf('\\') !== -1) {
      return '<span class="cmp-math">' + convertLatex(txt) + '</span>';
    }
    var hasDollar = txt.indexOf('$') !== -1;
    if (!hasDollar) {
      return escapeHtml(txt).replace(/\n/g, '<br>');
    }
    var result = '';
    var i = 0;
    while (i < txt.length) {
      var d2 = txt.indexOf('$$', i);
      var d1 = txt.indexOf('$', i);
      if (d1 === -1 && d2 === -1) {
        result += escapeHtml(txt.slice(i)).replace(/\n/g, '<br>');
        break;
      }
      if (d2 !== -1 && d2 === d1) {
        if (d2 > i) result += escapeHtml(txt.slice(i, d2)).replace(/\n/g, '<br>');
        var end2 = txt.indexOf('$$', d2 + 2);
        if (end2 === -1) {
          result += escapeHtml(txt.slice(d2));
          break;
        }
        result += '<span class="cmp-math cmp-math-block">' + convertLatex(txt.slice(d2 + 2, end2)) + '</span>';
        i = end2 + 2;
      } else {
        if (d1 > i) result += escapeHtml(txt.slice(i, d1)).replace(/\n/g, '<br>');
        var end1 = txt.indexOf('$', d1 + 1);
        if (end1 === -1) {
          result += escapeHtml(txt.slice(d1));
          break;
        }
        result += '<span class="cmp-math">' + convertLatex(txt.slice(d1 + 1, end1)) + '</span>';
        i = end1 + 1;
      }
    }
    return result;
  }

  window.CMPMath = { renderToHtml: renderToHtml, convertLatex: convertLatex, escapeHtml: escapeHtml };
})();
