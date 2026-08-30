/**
 * Tailwind is compiled to a static stylesheet (web/static/css/app.css, committed) by
 * scripts/build_css.sh, replacing the runtime Play CDN. The CDN's browser-side JIT installs a
 * document-wide MutationObserver that re-scans the whole DOM on every class change, which made
 * the /logs/ pull page's tab switches multi-hundred-ms tasks. See the plan in
 * ~/.claude/plans or the memory note project-logs-pull-page-perf.
 *
 * No theme extension: base.html never set a `tailwind.config` override, and the app is
 * always-dark via explicit bg-gray-950 etc. rather than `dark:` variants.
 */
module.exports = {
  content: ['./web/templates/**/*.html', './web/static/**/*.js'],
};
