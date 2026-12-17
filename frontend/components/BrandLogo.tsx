/** The Founder's Radar mark, drawn to match app/icon.svg. The F takes the text colour so it
 * reads on both themes. Decorative: every use sits next to the name in text. */
export function BrandLogo() {
  return (
    <svg viewBox="0 0 64 64" className="h-8 w-8 shrink-0" aria-hidden="true">
      <circle cx="32" cy="32" r="27" fill="none" stroke="#3354b8" strokeWidth="8" />
      <circle cx="32" cy="32" r="14" fill="#3354b8" />
      <path fill="currentColor" d="M21 15H43V24H31V28H38V36H31V48H21Z" />
      <circle cx="49" cy="13" r="7" fill="#ff5a36" fillOpacity="0.25" />
      <circle cx="49" cy="13" r="4" fill="#ff5a36" />
    </svg>
  );
}
