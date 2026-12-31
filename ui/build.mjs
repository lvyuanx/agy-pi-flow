import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import * as esbuild from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');
const srcDir = path.join(__dirname, 'src');
const distDir = path.join(__dirname, 'dist');

let appVersion = '2.0.0';
try {
  const manifest = JSON.parse(fs.readFileSync(path.join(rootDir, 'plugin.json'), 'utf-8'));
  if (typeof manifest?.version === 'string' && manifest.version.trim()) {
    appVersion = manifest.version.trim();
  }
} catch {
  // Fallback to default version if manifest is unavailable.
}

const result = await esbuild.build({
  entryPoints: [path.join(srcDir, 'main.ts')],
  bundle: true,
  format: 'iife',
  target: 'es2022',
  minify: true,
  write: false,
  platform: 'browser',
  define: {
    __APP_VERSION__: JSON.stringify(appVersion),
  },
});

const jsCode = result.outputFiles[0].text;
const template = fs.readFileSync(path.join(srcDir, 'template.html'), 'utf-8');
const html = template
  .replace(/__APP_VERSION__/g, appVersion)
  .replace('/*__APP_BUNDLE__*/', () => jsCode);

fs.mkdirSync(distDir, {recursive: true});
const outPath = path.join(distDir, 'board.html');
fs.writeFileSync(outPath, html, 'utf-8');
const kb = (Buffer.byteLength(html, 'utf-8') / 1024).toFixed(1);
console.log(`Built ${outPath} (v${appVersion}, ${kb} KiB)`);
