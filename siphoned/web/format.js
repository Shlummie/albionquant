/* Number, time and word formatting shared by every screen. No DOM access. */
(() => {
  "use strict";
  const finite = (x) => x != null && x !== "" && Number.isFinite(Number(x));

  // Exact silver: 18,800,000. Missing values read "—".
  function money(x) {
    return finite(x) ? Math.round(Number(x)).toLocaleString("en-US") : "—";
  }

  // Short silver for lists: 18.8M, 950k, 23.5k; below 10,000 the exact value.
  const UNITS = [
    [1e9, 1e9, "B"],
    [1e6, 1e6, "M"],
    [1e4, 1e3, "k"],
  ];
  function compact(x) {
    if (!finite(x)) return "—";
    const value = Number(x),
      size = Math.abs(value),
      sign = value < 0 ? "-" : "";
    for (let i = 0; i < UNITS.length; i++) {
      const [from, unit, suffix] = UNITS[i];
      if (size < from) continue;
      const short = Number((size / unit).toPrecision(3));
      // 999,999 rounds to "1000k": show the next unit instead.
      if (short >= 1000 && i > 0) return sign + Number((size / UNITS[i - 1][1]).toPrecision(3)) + UNITS[i - 1][2];
      return sign + short + suffix;
    }
    return money(value);
  }

  const oneDecimal = (v) => (v < 10 ? Number(v.toFixed(1)) : Math.round(v));
  // Seconds as words: "under a minute", "12 min", "2.5 h", "3 d".
  function duration(s) {
    if (!finite(s)) return "time unknown";
    const v = Math.max(0, Number(s));
    if (v < 60) return "under a minute";
    if (v < 3600) return Math.min(59, Math.max(1, Math.round(v / 60))) + " min";
    if (v < 86400) return oneDecimal(v / 3600) + " h";
    return oneDecimal(v / 86400) + " d";
  }
  function ago(s) {
    if (!finite(s)) return "time unknown";
    return Number(s) < 60 ? "just now" : duration(s) + " ago";
  }

  function percent(fraction, digits = 1) {
    return finite(fraction) ? (100 * Number(fraction)).toFixed(digits) + "%" : "—";
  }

  // plural(3, "item") → "3 items"; plural(1, "item") → "1 item".
  function plural(n, word, pluralWord = word + "s") {
    return money(n) + " " + (Number(n) === 1 ? word : pluralWord);
  }

  window.Fmt = { money, compact, duration, ago, percent, plural };
})();
