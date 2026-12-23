from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

class DockerBuildRegistryFallbackTests(unittest.TestCase):
    def test_no_docker_hub_frontend_or_base_image_dependency(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        renderer = (ROOT / "Dockerfile.video-renderer").read_text()
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertFalse(dockerfile.lstrip().startswith("# syntax=docker/dockerfile:"))
        self.assertIn("public.ecr.aws/docker/library/node:22-alpine", dockerfile)
        self.assertIn("public.ecr.aws/docker/library/python:3.12-slim", dockerfile)
        self.assertIn("public.ecr.aws/docker/library/ubuntu:24.04", renderer)
        self.assertIn("CHAT2API_NODE_BASE_IMAGE", compose)
        self.assertIn("CHAT2API_PYTHON_BASE_IMAGE", compose)
        self.assertIn("VIDEO_RENDERER_BASE_IMAGE", compose)

    def test_base_images_remain_operator_overridable(self):
        dockerfile = (ROOT / "Dockerfile").read_text()
        renderer = (ROOT / "Dockerfile.video-renderer").read_text()
        self.assertIn("ARG CHAT2API_NODE_BASE_IMAGE=", dockerfile)
        self.assertIn("ARG CHAT2API_PYTHON_BASE_IMAGE=", dockerfile)
        self.assertIn("ARG VIDEO_RENDERER_BASE_IMAGE=", renderer)

if __name__ == "__main__":
    unittest.main()
