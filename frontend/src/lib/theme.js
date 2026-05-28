// src/lib/theme.js
// Theme definitions and React context for the RAG Admin Panel.
// Two themes: 'dark' (default) and 'light'. ThemeContext provides the active
// theme object to all components. useTheme() is the consumer hook.
import { createContext, useContext } from "react";

export const themes = {
  dark: {
    bg: "#0c0b12", bgAlt: "#100f1a", surface: "#151320", surface2: "#1b1929",
    surfaceHover: "#201e30", border: "#2c2a48", borderLight: "#38355a",
    accent: "#d4a843", accent2: "#8b7cf7", accentMuted: "rgba(212,168,67,0.12)",
    accent2Muted: "rgba(139,124,247,0.10)",
    text: "#eae6f2", textSoft: "#a8a0be", textMuted: "#6b6480", textFaint: "#3e3958",
    success: "#3dbd6f", error: "#e85c6a", warning: "#e8a94c",
    // Solid, clearly visible bubbles — high contrast against the dark bg
    userBubble: "#4a3eb8",      // strong indigo-purple, clearly user
    userBubbleText: "#f0edff",  // near-white on indigo
    aiBubble: "#252242",        // deep violet — visible but distinct from bg
    aiBubbleBorder: "#3d3870",  // visible border
    chipBg: "#2e2b50",          // suggestion chip fill
    chipBorder: "#6c63d4",      // accent border on chips
    chipText: "#b8b0f5",        // light purple chip text
  },
  light: {
    bg: "#f6f5f0", bgAlt: "#efeee8", surface: "#ffffff", surface2: "#f0efe9",
    surfaceHover: "#e8e7e0", border: "#dddad0", borderLight: "#e8e6dc",
    accent: "#9a7b2d", accent2: "#6b5ce0", accentMuted: "rgba(154,123,45,0.08)",
    accent2Muted: "rgba(107,92,224,0.06)",
    text: "#1c1a24", textSoft: "#4a4658", textMuted: "#807a90", textFaint: "#c0bcc8",
    success: "#2d8f52", error: "#c94050", warning: "#b8842a",
    userBubble: "#5a4ee0",      // strong purple for user
    userBubbleText: "#ffffff",
    aiBubble: "#ffffff",
    aiBubbleBorder: "#d8d4f0",
    chipBg: "#eeecfb",
    chipBorder: "#9b8ef5",
    chipText: "#5a4ee0",
  },
};

export const ThemeContext = createContext(themes.dark);
export const useTheme = () => useContext(ThemeContext);