// src/lib/styles.js
// Global CSS template function for the RAG Admin Panel. gCSS(theme) returns a
// CSS string injected into a <style> tag in App.jsx. All colors reference the
// current theme object so dark/light switching updates globally without React re-renders.
export function gCSS(t) {
  return `
@import url('https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&family=Libre+Franklin:wght@300;400;500;600;700&family=DM+Mono:wght@400;500&family=Noto+Sans+Devanagari:wght@400;600&display=swap');
*{box-sizing:border-box;margin:0;padding:0;}
body{background:${t.bg};}
::-webkit-scrollbar{width:4px;}
::-webkit-scrollbar-track{background:transparent;}
::-webkit-scrollbar-thumb{background:${t.border};border-radius:10px;}
@keyframes pulse{0%,80%,100%{transform:scale(0.6);opacity:0.4;}40%{transform:scale(1);opacity:1;}}
@keyframes toastIn{from{transform:translateX(20px);opacity:0;}to{transform:translateX(0);opacity:1;}}
input::placeholder,textarea::placeholder{color:${t.textFaint};}
button{font-family:inherit;}
select{font-family:inherit;}
`;
}