// Shared line diff for the review console. LCS-based so unchanged lines stay
// aligned; used by the detail page (live edit diff) and the history page
// (original draft -> sent reply).
(function () {
  function lineDiff(a, b) {
    const A = (a || "").split("\n");
    const B = (b || "").split("\n");
    const n = A.length, m = B.length;
    const dp = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) {
      for (let j = m - 1; j >= 0; j--) {
        dp[i][j] = A[i] === B[j]
          ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const out = [];
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { out.push([" ", A[i]]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { out.push(["-", A[i]]); i++; }
      else { out.push(["+", B[j]]); j++; }
    }
    while (i < n) out.push(["-", A[i++]]);
    while (j < m) out.push(["+", B[j++]]);
    return out;
  }

  window.csRenderDiff = function (original, current, targetEl) {
    targetEl.innerHTML = "";
    for (const [op, line] of lineDiff(original, current)) {
      const div = document.createElement("div");
      if (op === "+") div.className = "diff-add";
      else if (op === "-") div.className = "diff-del";
      div.textContent = (op === " " ? "  " : op + " ") + line;
      targetEl.appendChild(div);
    }
  };
})();
