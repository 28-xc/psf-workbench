const path = require("node:path");
const esbuild = require("esbuild");
esbuild.buildSync({
  absWorkingDir: __dirname, entryPoints: ["app.tsx"], bundle: true, minify: true,
  outdir: "public", assetNames: "fonts/[name]", legalComments:"eof",
  loader: { ".woff": "file", ".woff2":"file", ".ttf":"file" },
  nodePaths: (process.env.NODE_PATH || "").split(path.delimiter).filter(Boolean),
});
