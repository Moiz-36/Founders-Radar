/** @type {import('next').NextConfig} */
const nextConfig = {
  // The end-to-end tests run their own dev server; a separate build folder keeps it from
  // clashing with a `next dev` you already have open.
  distDir: process.env.NEXT_DIST_DIR || ".next",
};

module.exports = nextConfig;
