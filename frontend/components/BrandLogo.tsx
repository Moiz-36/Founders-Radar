import Image from "next/image";

/** The Founder's Radar mark. Decorative: every use sits next to the name in text. */
export function BrandLogo() {
  return <Image src="/logo.png" alt="" width={32} height={32} className="h-8 w-8 shrink-0" priority />;
}
