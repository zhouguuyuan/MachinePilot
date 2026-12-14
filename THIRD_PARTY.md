# Sources and third-party licenses

MachinePilot-owned code, including the original T-C/T-G integration code, uses the root [MIT License](LICENSE). Third-party components retain their own copyright and license terms.

## Baton: Apache-2.0

- Upstream: https://github.com/wiloon/baton
- Pinned upstream commit: `9a1c299effea05dd6368bc2ad3a98fed6ce0e1f2`.
- Bundled directory: `src/machinepilot/plugins/smart_git/vendor/baton/`, containing the production Python package, required scripts/prompts, and configuration examples. Upstream Git history, virtual environments, and runtime data are excluded.
- Original copyright: Copyright 2026 Wang Yue. The complete [Apache-2.0 LICENSE](src/machinepilot/plugins/smart_git/vendor/baton/LICENSE) and [NOTICE](src/machinepilot/plugins/smart_git/vendor/baton/NOTICE) remain in source and distributions.
- Local differences: [baton-local.patch](src/machinepilot/plugins/smart_git/patches/baton-local.patch), regenerated against the pinned upstream files included in this distribution. It records maintenance mode, execution isolation, budgets, denial freezing, strict merge, MachinePilot privacy paths, configuration, templates, runtime entry points, and English integration text. Modified third-party files retain modification notices. This is a source record, not an installation step; it excludes tests and other upstream files not bundled here.

## Bundled frontend code

| Component | Upstream | Complete license |
| --- | --- | --- |
| React, React DOM, Scheduler | https://github.com/facebook/react | MIT; shared copyright and full text in [licenses/react.txt](licenses/react.txt) |
| Lucide React icons | https://github.com/lucide-icons/lucide | ISC, with Feather-derived icons under MIT; original authors, copyright, and both texts in [licenses/lucide.txt](licenses/lucide.txt) |

Complete notices for other production frontend dependencies, including Radix UI, transitive dependencies, and tslib's 0BSD, are retained in [licenses/frontend-dependencies.txt](licenses/frontend-dependencies.txt). Generate this file with `python3 -I frontend/collect-licenses.py` from installed dependencies matching the lockfile. The published `react-remove-scroll-bar@2.3.8` package lacked a LICENSE file, and its npm metadata's pinned upstream commit returned 404. Its entry explicitly identifies the package.json/README MIT declaration, original author, and standard MIT text; it does not claim to have retrieved the missing upstream file.

Versions follow `frontend/package-lock.json`. Vite production JavaScript retains license comments; complete notices also ship separately. After dependency updates, check both the table and distributed notices rather than inferring a license from a package name.

Other Python/frontend dependencies are installed through their package managers and retain upstream licenses. MachinePilot does not relicense them as MIT. Since the wheel combines MIT project code, Apache-2.0 Baton, ISC icons, and 0BSD material, its distribution metadata declares `MIT AND Apache-2.0 AND ISC AND 0BSD`. This does not change the license of MachinePilot-owned code.
