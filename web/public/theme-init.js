// 后端 CSP 禁止内联脚本，故以同源文件在 <head> 中同步加载。
(function () {
  var preference = "system";
  try {
    var stored = localStorage.getItem("workbench.theme");
    if (stored === "light" || stored === "dark") preference = stored;
  } catch (e) {
    // 存储不可用时按跟随系统处理。
  }
  var dark =
    preference === "dark" ||
    (preference === "system" &&
      (typeof window.matchMedia !== "function" || window.matchMedia("(prefers-color-scheme: dark)").matches));
  var root = document.documentElement;
  root.classList.toggle("dark", dark);
  root.style.colorScheme = dark ? "dark" : "light";
})();
