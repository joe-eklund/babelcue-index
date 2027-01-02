# Known vulnerabilities

Docker Scout checked `joeeklund/babelcue-index:latest` on 2027-01-02 at 12:27 UTC and found: **none**. [Scan run](https://github.com/joe-eklund/babelcue-index/actions/runs/53297329476)


Left out, because this project has checked that they are no problem here:

- [GHSA-xmj3-9gf7-h52w](https://scout.docker.com/v/GHSA-xmj3-9gf7-h52w) in pypi/setuptools@70.3.0: pip bundles only the pkg_resources module of setuptools 70.3.0. The vulnerable file, setuptools/wheel.py, is not in the image.
- [CVE-2025-47273](https://scout.docker.com/v/CVE-2025-47273) in pypi/setuptools@70.3.0: pip bundles only the pkg_resources module of setuptools 70.3.0. The vulnerable class PackageIndex, in setuptools/package_index.py, is not in the image. The full setuptools in the image is a fixed version.
- [CVE-2026-59890](https://scout.docker.com/v/CVE-2026-59890) in pypi/setuptools@70.3.0: pip bundles only the pkg_resources module of setuptools 70.3.0. The vulnerable class FileList of 70.3.0 is not in the image. The full setuptools in the image is a fixed version.

Vulnerabilities that Docker has examined in its base images and found not to be a problem there are left out. This page is replaced by every scan.
