/** The Founder's Radar mark on its black square. The browser-tab icon (app/icon.svg) is the
 * same mark without the square. Decorative: every use sits next to the name in text. */
export function BrandLogo() {
  return (
    <svg viewBox="0 0 64 64" className="h-8 w-8 shrink-0" aria-hidden="true">
      <rect width="64" height="64" rx="14" fill="#0a0a0a" />
      <circle cx="32" cy="32" r="22" fill="none" stroke="#3a5fd9" strokeWidth="6.5" />
      <circle cx="32" cy="32" r="11" fill="#3a5fd9" />
      <path fill="#ffffff" d="M23.5 18.5H41V25.5H31V29H37V35.5H31V45.5H23.5Z" />
      <circle cx="47" cy="17" r="5.5" fill="#ff5a36" fillOpacity="0.3" />
      <circle cx="47" cy="17" r="3.2" fill="#ff5a36" />
    </svg>
  );
}
