/** @type {import('next').NextConfig} */

// NEXT_OUTPUT=export (set by the AWS deploy in infra/frontend.tf) builds a
// static site into out/ for S3 + CloudFront: the app has no server routes,
// so nothing is lost. Otherwise build the standalone server used by the
// Docker image / docker compose.
const isExport = process.env.NEXT_OUTPUT === "export";

const nextConfig = {
  output: isExport ? "export" : "standalone",
  // Export /dashboard as dashboard/index.html (CloudFront rewrites to it).
  trailingSlash: isExport,
  images: { unoptimized: isExport },
  eslint: {
    ignoreDuringBuilds: true,
  },
};

module.exports = nextConfig;
