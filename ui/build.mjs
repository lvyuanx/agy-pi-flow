import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import * as esbuild from 'esbuild';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.join(__dirname, 'src');
const distDir = path.join(__dirname, 'dist');

const result = await esbuild.build({
  entryPoints: [path.join(srcDir, 'main.ts')],
  bundle: true,
  format: 'iife',
  target: 'es2022',
  minify: true,
  write: false,
  platform: 'browser',
});

const jsCode = result.outputFiles[0].text;
const template = fs.readFileSync(path.join(srcDir, 'template.html'), 'utf-8');
const html = template.replace('/*__APP_BUNDLE__*/', () => jsCode);

fs.mkdirSync(distDir, {recursive: true});
const outPath = path.join(distDir, 'monitor.html');
fs.writeFileSync(outPath, html, 'utf-8');
const kb = (Buffer.byteLength(html, 'utf-8') / 1024).toFixed(1);
console.log(`Built ${outPath} (${kb} KiB)`);
