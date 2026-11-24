// 首屏渲染前应用界面主题，避免浅色与深色之间闪烁。
// 后端 CSP 禁止内联脚本，故以同源文件在 <head> 中同步加载。
// 规则须与 src/lib/theme.ts 保持一致：偏好键、取值和无法探测系统主题时回退深色。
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
