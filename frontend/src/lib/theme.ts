/**
 * Tema seçimi: "system" cihazın ayarını izler, "dark" / "light" / "blue" sabitler. Seçim yalnızca bu
 * tarayıcıda (localStorage) tutulur; okunamazsa sessizce cihaz ayarına düşer.
 */
export type Theme = "system" | "dark" | "light" | "blue";

const KEY = "eva.theme";

export function getTheme(): Theme {
  try {
    const value = localStorage.getItem(KEY);
    return value === "dark" || value === "light" || value === "blue" ? value : "system";
  } catch {
    return "system";
  }
}

export function setTheme(theme: Theme): void {
  try {
    if (theme === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, theme);
  } catch {
    /* depolama kapalıysa seçim yalnızca bu sayfada geçerli olur */
  }
  applyTheme(theme);
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement;
  if (theme === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
}

/** Sayfa çizilmeden önce çalışan küçük betik: yanlış temanın bir an görünmesini önler. */
export const THEME_BOOT_SCRIPT = `try{var t=localStorage.getItem("${KEY}");if(t==="dark"||t==="light"||t==="blue")document.documentElement.setAttribute("data-theme",t)}catch(e){}`;
