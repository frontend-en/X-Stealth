import React, { createContext, useContext, useLayoutEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";
import { Button } from "./ui";

const ThemeContext = createContext(null);
const storageKey = "x-stealth-theme";

export function ThemeProvider({ children }) {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme === "dark" ? "dark" : "light");

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(storageKey, theme);
    } catch {
      // The switch still works for this page when browser storage is unavailable.
    }
  }, [theme]);

  return <ThemeContext.Provider value={{ theme, setTheme }}>{children}</ThemeContext.Provider>;
}

export function ThemeToggle() {
  const { theme, setTheme } = useContext(ThemeContext);
  const dark = theme === "dark";
  return <Button className="button button-secondary theme-toggle" icon={dark ? Sun : Moon}
    aria-label="Тёмная тема" aria-pressed={dark}
    title={dark ? "Переключить на светлую тему" : "Переключить на тёмную тему"}
    onClick={() => setTheme(dark ? "light" : "dark")}><span>Тема</span></Button>;
}
