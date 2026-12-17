import type { NextConfig } from "next";

const config: NextConfig = {
	// `output: "standalone"` is deliberately NOT set. In a pnpm workspace the standalone
	// tree ships empty symlinked node_modules, so `node server.js` fails with "Cannot find
	// module 'next'". The compose image uses `next start` with the real .next build + full
	// node_modules instead; keeping `output: standalone` here would print a confusing
	// warning on every `next start`.
	reactStrictMode: true,
	allowedDevOrigins: ["dots.delivstat.com"],
	// CopilotKit 1.93 lazily imports `maplibre-gl` (an optional peer) for its generative-UI map
	// widget, which dots never renders. Webpack resolves even a lazy import, so point it at an
	// empty module instead of shipping a map library.
	webpack: (webpackConfig) => {
		webpackConfig.resolve ??= {};
		webpackConfig.resolve.alias = { ...webpackConfig.resolve.alias, "maplibre-gl": false };
		return webpackConfig;
	},
};

export default config;
