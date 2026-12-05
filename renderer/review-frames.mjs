import {readFile, rm} from 'node:fs/promises';
import {resolve} from 'node:path';
import {bundle} from '@remotion/bundler';
import {openBrowser, renderStill, selectComposition} from '@remotion/renderer';

const [spec, publicDir, bundleDir] = process.argv.slice(2);
const jobs = JSON.parse(await readFile(spec, 'utf8'));
const serveUrl = await bundle({
  entryPoint: resolve('src/index.ts'),
  publicDir,
  outDir: bundleDir,
  symlinkPublicDir: true,
});
const browser = await openBrowser('chrome', {logLevel: 'warn',
  browserExecutable: process.env.REMOTION_BROWSER_EXECUTABLE || null});
try {
  for (const job of jobs) {
    const inputProps = JSON.parse(await readFile(job.timeline, 'utf8'));
    const composition = await selectComposition({
      serveUrl, inputProps, id: 'Short9x16', puppeteerInstance: browser, logLevel: 'warn',
    });
    for (const {frame, file} of job.frames) {
      await renderStill({
        serveUrl, inputProps, composition, frame, output: file,
        imageFormat: 'jpeg', scale: 0.5, puppeteerInstance: browser, logLevel: 'warn',
      });
    }
  }
} finally {
  await browser.close({silent: true});
  await rm(bundleDir, {recursive: true, force: true});
}
