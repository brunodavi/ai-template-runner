from tomllib import loads
from unittest import TestCase

from test.helpers import get_root


class TestBuildSystem(TestCase):
    def test_requires_pax_capable_uv_build(self):
        build_system = loads(
            (get_root() / 'pyproject.toml').read_text()
        )['build-system']

        self.assertEqual(build_system['build-backend'], 'uv_build')
        self.assertIn(
            'uv_build>=0.13.0,<0.15.0',
            build_system['requires'],
        )
