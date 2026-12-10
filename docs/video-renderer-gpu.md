# Video renderer GPU acceleration

The default `docker-compose.yml` keeps the isolated renderer portable. It probes the
OpenGL renderer at startup and uses hardware acceleration when a GPU is exposed;
otherwise it explicitly falls back to Mesa software rendering. The selected device,
OpenGL vendor and renderer are written into each task's `render/render_manifest.json`
so visual review and troubleshooting can distinguish GPU from CPU output.

## NVIDIA host

1. Install a supported NVIDIA driver and NVIDIA Container Toolkit on the Docker host.
2. Verify that `docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`
   can see the host GPU.
3. Build and start the renderer with the GPU override:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.gpu.yml build video-renderer
   docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d video-renderer
   ```

The GPU overlay sets `VIDEO_RENDER_DEVICE=gpu`; the renderer fails closed if no
hardware OpenGL device is visible. This prevents a requested GPU job from silently
running on CPU.

## CPU fallback

Use the default stack without the GPU overlay. `VIDEO_RENDER_DEVICE=auto` selects
GPU when a hardware OpenGL renderer is visible and otherwise uses software rendering.
Set `VIDEO_RENDER_DEVICE=cpu` to force the software path for reproducible diagnostics.
