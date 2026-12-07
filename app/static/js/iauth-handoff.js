(() => {
  const s = document.currentScript;
  const app = s.dataset.app || "ibhax";
  const next = decodeURIComponent(s.dataset.next || "");
  const key = s.dataset.storageKey || "";
  let theme = s.dataset.defaultTheme || "aurora";
  try { theme = (key && localStorage.getItem(key)) || theme; } catch (_) {}
  const aliases = JSON.parse(s.dataset.aliases || "{}");
  theme = aliases[theme] || theme;
  const allowed = new Set(["aurora","ember","nova","ink","noir","stage","composio","forest","dusk","telemetry","terminal","daylight","paper","sepia","mist","dawn","apple","bmw","meta","elevenlabs","dji","expo","figma","slack","notion","field","crayon"]);
  if (!allowed.has(theme)) theme = s.dataset.defaultTheme || "aurora";
  location.replace("https://iauth.ibhax.com/sso/login?app=" + encodeURIComponent(app) + "&theme=" + encodeURIComponent(theme) + "&next=" + encodeURIComponent(next));
})();
