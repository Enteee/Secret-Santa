#!/usr/bin/env python

from setuptools import setup, find_packages

setup(
    name="secretsanta",
    version="1.1",
    packages=find_packages(exclude=["tests", "tests.*"]),
    # Runtime dependencies are provided by Nix (see derivation.nix).
    install_requires=[],
    extras_require={
        "dev": [
            "ipdb",
            "pytest",
            "httpx",
        ]
    },
    entry_points={
        "console_scripts": [
            "secretsanta=secretsanta.cli:main",
        ]
    },
)
