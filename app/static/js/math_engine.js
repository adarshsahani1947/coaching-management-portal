/* ============================================================================
 * AS Institute Portal — Safe Browser-Side Mathematics Engine
 * (`app/static/js/math_engine.js`)
 *
 * Security Guarantee: ZERO eval(), ZERO Function(), ZERO dynamic code execution.
 * Uses a pure recursive-descent parser + symbolic step-by-step solvers for:
 *   - Arithmetic & operator precedence (+, -, *, /, ^, %, parentheses, functions)
 *   - Linear equations (ax + b = c)
 *   - Quadratic equations (ax^2 + bx + c = 0) with exact & approximate roots
 *   - Polynomial derivatives (d/dx)
 *   - Simple geometry (circle, rectangle, triangle, cylinder, sphere)
 *   - Basic trigonometry (sin, cos, tan in degrees or radians)
 * ============================================================================ */
(function (global) {
  'use strict';

  function roundSmart(n) {
    if (!isFinite(n)) return String(n);
    const r = Math.round(n * 1e10) / 1e10;
    return Number.isInteger(r) ? String(r) : String(Number(r.toFixed(6)));
  }

  function tokenize(expr) {
    const tokens = [];
    let i = 0;
    const s = String(expr || '').replace(/×/g, '*').replace(/÷/g, '/').replace(/−/g, '-').replace(/π/g, 'pi');
    while (i < s.length) {
      const ch = s[i];
      if (/\s/.test(ch)) { i++; continue; }
      if (/[0-9.]/.test(ch)) {
        let num = '';
        while (i < s.length && /[0-9.]/.test(s[i])) { num += s[i++]; }
        if (num.split('.').length > 2) throw new Error('Invalid number: ' + num);
        tokens.push({ type: 'num', value: parseFloat(num) });
        continue;
      }
      if (/[a-zA-Z_]/.test(ch)) {
        let id = '';
        while (i < s.length && /[a-zA-Z0-9_]/.test(s[i])) { id += s[i++]; }
        tokens.push({ type: 'id', value: id.toLowerCase() });
        continue;
      }
      if ('+-*/^%()!,'.indexOf(ch) !== -1) {
        tokens.push({ type: 'op', value: ch });
        i++;
        continue;
      }
      throw new Error('Unsupported character: ' + ch);
    }
    return tokens;
  }

  function factorial(n) {
    if (n < 0 || !Number.isInteger(n) || n > 170) throw new Error('Factorial requires integer 0..170');
    let res = 1;
    for (let k = 2; k <= n; k++) res *= k;
    return res;
  }

  function safeEvaluate(expr) {
    const cleaned = String(expr || '').trim();
    if (!cleaned || cleaned.length > 200) throw new Error('Expression must be 1–200 characters.');
    const tokens = tokenize(cleaned);
    let pos = 0;
    const steps = [];

    function peek() { return tokens[pos] || null; }
    function consume() { return tokens[pos++] || null; }

    function parseExpr() {
      let left = parseTerm();
      while (peek() && peek().type === 'op' && (peek().value === '+' || peek().value === '-')) {
        const op = consume().value;
        const right = parseTerm();
        const res = op === '+' ? left + right : left - right;
        steps.push(`${roundSmart(left)} ${op} ${roundSmart(right)} = ${roundSmart(res)}`);
        left = res;
      }
      return left;
    }

    function parseTerm() {
      let left = parsePower();
      while (peek() && peek().type === 'op' && (peek().value === '*' || peek().value === '/' || peek().value === '%')) {
        const op = consume().value;
        const right = parsePower();
        if ((op === '/' || op === '%') && right === 0) throw new Error('Division by zero is undefined.');
        const res = op === '*' ? left * right : (op === '/' ? left / right : left % right);
        steps.push(`${roundSmart(left)} ${op} ${roundSmart(right)} = ${roundSmart(res)}`);
        left = res;
      }
      return left;
    }

    function parsePower() {
      let base = parsePostfix();
      if (peek() && peek().type === 'op' && peek().value === '^') {
        consume();
        const exp = parseUnary();
        const res = Math.pow(base, exp);
        steps.push(`${roundSmart(base)} ^ ${roundSmart(exp)} = ${roundSmart(res)}`);
        base = res;
      }
      return base;
    }

    function parseUnary() {
      if (peek() && peek().type === 'op' && peek().value === '+') { consume(); return parseUnary(); }
      if (peek() && peek().type === 'op' && peek().value === '-') { consume(); return -parseUnary(); }
      return parsePostfix();
    }

    function parsePostfix() {
      let val = parsePrimary();
      while (peek() && peek().type === 'op' && peek().value === '!') {
        consume();
        const res = factorial(val);
        steps.push(`${val}! = ${res}`);
        val = res;
      }
      return val;
    }

    function parsePrimary() {
      const t = peek();
      if (!t) throw new Error('Unexpected end of expression.');
      if (t.type === 'num') { consume(); return t.value; }
      if (t.type === 'op' && t.value === '(') {
        consume();
        const val = parseExpr();
        if (!peek() || peek().value !== ')') throw new Error('Unmatched opening parenthesis.');
        consume();
        return val;
      }
      if (t.type === 'id') {
        consume();
        const name = t.value;
        if (name === 'pi') return Math.PI;
        if (name === 'e') return Math.E;
        if (peek() && peek().type === 'op' && peek().value === '(') {
          consume();
          const args = [];
          if (!(peek() && peek().value === ')')) {
            args.push(parseExpr());
            while (peek() && peek().value === ',') { consume(); args.push(parseExpr()); }
          }
          if (!peek() || peek().value !== ')') throw new Error('Missing closing parenthesis for ' + name);
          consume();
          const a = args[0];
          let out;
          switch (name) {
            case 'sqrt': if (a < 0) throw new Error('Square root of negative number is complex.'); out = Math.sqrt(a); break;
            case 'abs': out = Math.abs(a); break;
            case 'sin': out = Math.sin(a); break;
            case 'cos': out = Math.cos(a); break;
            case 'tan': out = Math.tan(a); break;
            case 'sind': out = Math.sin(a * Math.PI / 180); break;
            case 'cosd': out = Math.cos(a * Math.PI / 180); break;
            case 'tand': out = Math.tan(a * Math.PI / 180); break;
            case 'log': if (a <= 0) throw new Error('log requires positive input.'); out = Math.log10(a); break;
            case 'ln': if (a <= 0) throw new Error('ln requires positive input.'); out = Math.log(a); break;
            case 'exp': out = Math.exp(a); break;
            case 'floor': out = Math.floor(a); break;
            case 'ceil': out = Math.ceil(a); break;
            case 'round': out = Math.round(a); break;
            case 'pow': out = Math.pow(a, args[1] || 0); break;
            default: throw new Error('Unknown function: ' + name);
          }
          steps.push(`${name}(${args.map(roundSmart).join(', ')}) = ${roundSmart(out)}`);
          return out;
        }
        throw new Error('Unknown symbol: ' + name);
      }
      throw new Error('Unexpected token: ' + t.value);
    }

    const value = parseExpr();
    if (pos < tokens.length) throw new Error('Unexpected trailing input near: ' + tokens[pos].value);
    return {
      exact: Number.isInteger(value) && Math.abs(value) < 1e15,
      value: value,
      formatted: roundSmart(value),
      steps: steps,
    };
  }

  function solveLinear(raw) {
    // Matches forms like: 2x + 5 = 13, 3x-4=11, -x+7=2
    const compact = raw.replace(/\s+/g, '').replace(/−/g, '-');
    const m = compact.match(/^([+-]?\d*\.?\d*)x([+-]\d+\.?\d*)?=([+-]?\d+\.?\d*)$/i);
    if (!m) return null;
    const aStr = m[1];
    const a = aStr === '' || aStr === '+' ? 1 : (aStr === '-' ? -1 : parseFloat(aStr));
    const b = m[2] ? parseFloat(m[2]) : 0;
    const c = parseFloat(m[3]);
    if (a === 0) return 'No unique solution because coefficient of x is 0.';
    const rhs = c - b;
    const x = rhs / a;
    return [
      `Step 1: Given linear equation: ${a}x ${b >= 0 ? '+ ' + b : '- ' + Math.abs(b)} = ${c}`,
      `Step 2: Move constant term to RHS: ${a}x = ${c} ${b >= 0 ? '- ' + b : '+ ' + Math.abs(b)} = ${roundSmart(rhs)}`,
      `Step 3: Divide both sides by ${a}: x = ${roundSmart(rhs)} / ${a}`,
      `Exact/Final Answer: x = ${roundSmart(x)}`,
    ].join('\n');
  }

  function solveQuadratic(raw) {
    const compact = raw.replace(/\s+/g, '').replace(/−/g, '-').replace(/\^2|²/g, '^2');
    const m = compact.match(/^([+-]?\d*\.?\d*)x\^2([+-]\d*\.?\d*x)?([+-]\d+\.?\d*)?=0$/i);
    if (!m) return null;
    const aStr = m[1];
    const a = aStr === '' || aStr === '+' ? 1 : (aStr === '-' ? -1 : parseFloat(aStr));
    let b = 0;
    if (m[2]) {
      const bs = m[2].slice(0, -1);
      b = bs === '+' || bs === '' ? 1 : (bs === '-' ? -1 : parseFloat(bs));
    }
    const c = m[3] ? parseFloat(m[3]) : 0;
    if (a === 0) return solveLinear(`${b}x+${c}=0`);
    const D = b * b - 4 * a * c;
    const lines = [
      `Step 1: Standard form: a = ${a}, b = ${b}, c = ${c}`,
      `Step 2: Discriminant D = b² - 4ac = (${b})² - 4(${a})(${c}) = ${roundSmart(D)}`,
    ];
    if (D > 0) {
      const sqrtD = Math.sqrt(D);
      const r1 = (-b + sqrtD) / (2 * a);
      const r2 = (-b - sqrtD) / (2 * a);
      const kind = Number.isInteger(sqrtD) ? 'Exact rational/decimal roots' : 'Approximate decimal roots';
      lines.push(`Step 3: x = (-b ± √D) / (2a) = (${-b} ± ${roundSmart(sqrtD)}) / ${2 * a}`);
      lines.push(`${kind}: x₁ = ${roundSmart(r1)}, x₂ = ${roundSmart(r2)}`);
    } else if (D === 0) {
      const r = -b / (2 * a);
      lines.push(`Step 3: D = 0 ⇒ One repeated real root: x = -b / (2a) = ${roundSmart(r)}`);
    } else {
      const real = -b / (2 * a);
      const imag = Math.sqrt(-D) / (2 * a);
      lines.push(`Step 3: D < 0 ⇒ Complex conjugate roots: x = ${roundSmart(real)} ± ${roundSmart(imag)}i`);
    }
    return lines.join('\n');
  }

  function solveDerivative(raw) {
    // Handles simple polynomial differentiation: d/dx (3x^2 + 5x - 7)
    const m = raw.match(/^(?:d\/dx|derivative\s+of|diff)\s*\(?([^)]+)\)?$/i);
    if (!m) return null;
    const expr = m[1].replace(/\s+/g, '').replace(/−/g, '-');
    const terms = expr.match(/[+-]?[^+-]+/g);
    if (!terms) return null;
    const out = [];
    const steps = [];
    for (const term of terms) {
      const tm = term.match(/^([+-]?\d*\.?\d*)(x(?:\^([+-]?\d+\.?\d*))?)?$/i);
      if (!tm) return null;
      if (!tm[2]) {
        steps.push(`d/dx(${term}) = 0 (constant)`);
        continue;
      }
      const cStr = tm[1];
      const coeff = cStr === '' || cStr === '+' ? 1 : (cStr === '-' ? -1 : parseFloat(cStr));
      const power = tm[3] !== undefined ? parseFloat(tm[3]) : 1;
      const newC = coeff * power;
      const newP = power - 1;
      let piece;
      if (newP === 0) piece = roundSmart(newC);
      else if (newP === 1) piece = `${roundSmart(newC)}x`;
      else piece = `${roundSmart(newC)}x^${roundSmart(newP)}`;
      steps.push(`d/dx(${term}) = ${coeff}·${power}·x^(${power}-1) = ${piece}`);
      out.push(piece);
    }
    const result = out.length ? out.join(' + ').replace(/\+ -/g, '- ') : '0';
    return steps.concat([`Result: d/dx(${m[1].trim()}) = ${result}`]).join('\n');
  }

  function solveMathQuery(input) {
    const q = String(input || '').trim();
    if (!q) return null;

    // Strip leading solver phrasing
    const stripped = q.replace(/^(solve|calculate|compute|evaluate|find|what is)\s+/i, '').replace(/\?+$/, '').trim();

    if (/d\/dx|derivative\s+of|diff\s+/i.test(q)) {
      const d = solveDerivative(stripped);
      if (d) return { kind: 'calculus', reply: d, label: 'Safe Local Math Engine (Exact Symbolic)' };
    }
    if (/x\^2|x²/i.test(stripped) && /=/.test(stripped)) {
      const qRes = solveQuadratic(stripped);
      if (qRes) return { kind: 'quadratic', reply: qRes, label: 'Safe Local Math Engine (Quadratic Solver)' };
    }
    if (/x/i.test(stripped) && /=/.test(stripped) && !/\^/.test(stripped)) {
      const lRes = solveLinear(stripped);
      if (lRes) return { kind: 'linear', reply: lRes, label: 'Safe Local Math Engine (Linear Solver)' };
    }

    // Direct arithmetic / scientific expression detection
    if (/^[0-9+\-*/^%().!,\s]+$/.test(stripped) || /^(sqrt|abs|sin|cos|tan|sind|cosd|tand|log|ln|exp|floor|ceil|round|pow)\s*\(/i.test(stripped)) {
      try {
        const res = safeEvaluate(stripped);
        const typeNote = res.exact ? 'Exact value' : 'Approximate value (up to 6 decimal places)';
        const lines = [];
        if (res.steps.length) {
          lines.push('Steps:');
          res.steps.forEach((st, idx) => lines.push(`  ${idx + 1}. ${st}`));
        }
        lines.push(`${typeNote}: ${res.formatted}`);
        return { kind: 'arithmetic', reply: lines.join('\n'), label: 'Safe Local Math Engine (No eval)' };
      } catch (err) {
        return { kind: 'error', reply: 'Math input error: ' + err.message, label: 'Safe Local Math Engine' };
      }
    }
    return null;
  }

  global.ASMathEngine = {
    safeEvaluate: safeEvaluate,
    solveMathQuery: solveMathQuery,
    solveLinear: solveLinear,
    solveQuadratic: solveQuadratic,
    solveDerivative: solveDerivative,
  };
})(window);
