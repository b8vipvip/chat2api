#!/usr/bin/env python3
"""Trusted Blender compiler for the constrained Chat2API video scene DSL."""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def rgb(value):
    return (float(value[0]), float(value[1]), float(value[2]), 1.0)


def make_material(name, spec, reference_dir: Path):
    spec = spec or {}
    color = spec.get("color", [0.6, 0.6, 0.6])
    material = bpy.data.materials.new(name=name)
    material.diffuse_color = rgb(color)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    shader = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    if shader is None:
        shader = nodes.new("ShaderNodeBsdfPrincipled")
    shader.inputs["Base Color"].default_value = rgb(color)
    shader.inputs["Metallic"].default_value = float(spec.get("metallic", 0.0))
    shader.inputs["Roughness"].default_value = float(spec.get("roughness", 0.65))
    emission = float(spec.get("emission", 0.0))
    if "Emission Color" in shader.inputs:
        shader.inputs["Emission Color"].default_value = rgb(color)
        shader.inputs["Emission Strength"].default_value = emission
    elif "Emission" in shader.inputs:
        shader.inputs["Emission"].default_value = rgb(color)
    image_index = spec.get("image_reference")
    if image_index is not None:
        manifest_path = reference_dir / "manifest.json"
        if manifest_path.is_file():
            manifest = read_json(manifest_path)
            match = next((item for item in manifest if item.get("index") == image_index), None)
            if match:
                image_path = (reference_dir / str(match["filename"])).resolve()
                if image_path.is_relative_to(reference_dir.resolve()) and image_path.is_file():
                    image = bpy.data.images.load(str(image_path), check_existing=True)
                    texture = nodes.new("ShaderNodeTexImage")
                    texture.image = image
                    texture.interpolation = "Linear"
                    links.new(texture.outputs["Color"], shader.inputs["Base Color"])
    output = next((node for node in nodes if node.type == "OUTPUT_MATERIAL"), None)
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
    if not any(link.from_node == shader and link.to_node == output for link in links):
        links.new(shader.outputs["BSDF"], output.inputs["Surface"])
    return material


def primitive(kind: str, location=(0, 0, 0)):
    if kind == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, location=location)
    elif kind == "cube":
        bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    elif kind == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=1, depth=2, location=location)
    elif kind == "cone":
        bpy.ops.mesh.primitive_cone_add(vertices=32, radius1=1, radius2=0, depth=2, location=location)
    elif kind == "torus":
        bpy.ops.mesh.primitive_torus_add(major_segments=48, minor_segments=12, location=location)
    elif kind == "plane":
        bpy.ops.mesh.primitive_plane_add(size=2, location=location)
    else:
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=1, location=location)
    return bpy.context.object


def add_part(parent, kind, location, scale, material, rotation=(0, 0, 0), name="part"):
    obj = primitive(kind, (0, 0, 0))
    obj.name = name
    obj.parent = parent
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.location = location
    obj.scale = scale
    obj.rotation_euler = rotation
    if material:
        obj.data.materials.append(material)
    if obj.type == "MESH":
        for polygon in obj.data.polygons:
            polygon.use_smooth = kind in {"sphere", "cylinder", "cone", "torus", "rock"}
    return obj


def composite_root(name, spec):
    root = bpy.data.objects.new(name, None)
    bpy.context.collection.objects.link(root)
    root.location = spec.get("position", [0, 0, 0])
    root.scale = spec.get("scale", [1, 1, 1])
    root.rotation_euler = [math.radians(v) for v in spec.get("rotation", [0, 0, 0])]
    return root


def build_astronaut(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    white = material
    dark = make_material(name + "_dark", {"color": [0.055, 0.075, 0.09], "metallic": 0.25, "roughness": 0.4}, reference_dir)
    visor = make_material(name + "_visor", {"color": [0.035, 0.12, 0.19], "metallic": 0.8, "roughness": 0.12}, reference_dir)
    gold = make_material(name + "_gold", {"color": [0.85, 0.55, 0.16], "metallic": 0.75, "roughness": 0.25}, reference_dir)
    add_part(root, "cube", (0, 0, 1.18), (0.56, 0.36, 0.72), white, name=name + "_torso")
    add_part(root, "cube", (0, 0.28, 1.22), (0.38, 0.24, 0.58), dark, name=name + "_backpack")
    add_part(root, "sphere", (0, 0, 1.93), (0.39, 0.39, 0.4), white, name=name + "_helmet")
    add_part(root, "sphere", (0, -0.315, 1.94), (0.285, 0.11, 0.24), visor, name=name + "_visor")
    add_part(root, "cube", (0, -0.195, 1.42), (0.18, 0.035, 0.2), gold, name=name + "_chest_badge")
    add_part(root, "cylinder", (-0.43, 0, 1.2), (0.13, 0.13, 0.64), white, (0, 0, -0.12), name=name + "_left_arm")
    add_part(root, "cylinder", (0.43, 0, 1.2), (0.13, 0.13, 0.64), white, (0, 0, 0.12), name=name + "_right_arm")
    add_part(root, "sphere", (-0.46, -0.02, 0.86), (0.14, 0.14, 0.14), dark, name=name + "_left_glove")
    add_part(root, "sphere", (0.46, -0.02, 0.86), (0.14, 0.14, 0.14), dark, name=name + "_right_glove")
    add_part(root, "cylinder", (-0.18, 0, 0.47), (0.16, 0.16, 0.58), white, name=name + "_left_leg")
    add_part(root, "cylinder", (0.18, 0, 0.47), (0.16, 0.16, 0.58), white, name=name + "_right_leg")
    add_part(root, "cube", (-0.18, -0.06, 0.12), (0.31, 0.42, 0.18), dark, name=name + "_left_boot")
    add_part(root, "cube", (0.18, -0.06, 0.12), (0.31, 0.42, 0.18), dark, name=name + "_right_boot")
    return root


def build_habitat(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    shell = material
    dark = make_material(name + "_window", {"color": [0.025, 0.08, 0.12], "metallic": 0.6, "roughness": 0.18}, reference_dir)
    trim = make_material(name + "_trim", {"color": [0.82, 0.56, 0.2], "metallic": 0.72, "roughness": 0.28}, reference_dir)
    add_part(root, "cylinder", (0, 0, 1.0), (1.0, 1.0, 1.0), shell, (0, math.pi / 2, 0), name=name + "_module")
    add_part(root, "sphere", (-1.0, 0, 1.0), (0.35, 0.95, 0.95), shell, name=name + "_left_cap")
    add_part(root, "sphere", (1.0, 0, 1.0), (0.35, 0.95, 0.95), shell, name=name + "_right_cap")
    for index, x in enumerate([-0.48, 0.0, 0.48]):
        add_part(root, "cube", (x, -0.89, 1.05), (0.28, 0.045, 0.36), dark, name=name + "_window_%d" % index)
        add_part(root, "cube", (x, -0.93, 1.05), (0.31, 0.025, 0.04), trim, name=name + "_window_trim_%d" % index)
    for index, x in enumerate([-0.65, 0.65]):
        add_part(root, "cylinder", (x, 0, 0.2), (0.08, 0.08, 0.7), trim, name=name + "_support_%d" % index)
    add_part(root, "cylinder", (0, 0.95, 1.8), (0.045, 0.045, 0.65), trim, name=name + "_antenna")
    add_part(root, "sphere", (0, 0.95, 2.15), (0.13, 0.13, 0.13), trim, name=name + "_antenna_tip")
    return root


def build_rover(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    dark = make_material(name + "_wheel", {"color": [0.035, 0.04, 0.045], "metallic": 0.25, "roughness": 0.85}, reference_dir)
    glass = make_material(name + "_sensor", {"color": [0.08, 0.22, 0.3], "metallic": 0.75, "roughness": 0.15}, reference_dir)
    add_part(root, "cube", (0, 0, 0.62), (1.35, 0.9, 0.42), material, name=name + "_body")
    add_part(root, "cube", (0.38, -0.03, 0.96), (0.45, 0.5, 0.3), glass, name=name + "_sensor")
    for x in [-0.52, 0.52]:
        for y in [-0.48, 0.48]:
            add_part(root, "cylinder", (x, y, 0.28), (0.27, 0.16, 0.16), dark, (math.pi / 2, 0, 0), name=name + "_wheel")
    add_part(root, "cylinder", (-0.45, 0.1, 1.35), (0.04, 0.04, 0.52), material, name=name + "_mast")
    return root


def build_robot(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    dark = make_material(name + "_dark", {"color": [0.04, 0.07, 0.09], "metallic": 0.65, "roughness": 0.25}, reference_dir)
    add_part(root, "cube", (0, 0, 1.0), (0.65, 0.42, 0.68), material, name=name + "_body")
    add_part(root, "cube", (0, -0.03, 1.52), (0.48, 0.38, 0.42), material, name=name + "_head")
    add_part(root, "sphere", (-0.13, -0.235, 1.55), (0.07, 0.035, 0.07), dark, name=name + "_eye_l")
    add_part(root, "sphere", (0.13, -0.235, 1.55), (0.07, 0.035, 0.07), dark, name=name + "_eye_r")
    for x in [-0.48, 0.48]:
        add_part(root, "cylinder", (x, 0, 1.02), (0.12, 0.12, 0.55), material, name=name + "_arm")
        add_part(root, "cylinder", (x * 0.42, 0, 0.34), (0.13, 0.13, 0.52), material, name=name + "_leg")
    return root


def build_solar_panel(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    dark = make_material(name + "_cells", {"color": [0.025, 0.075, 0.16], "metallic": 0.78, "roughness": 0.2}, reference_dir)
    add_part(root, "cube", (0, 0, 0), (2.0, 1.1, 0.07), dark, name=name + "_panel")
    for x in [-0.65, -0.32, 0, 0.32, 0.65]:
        add_part(root, "cube", (x, 0, 0.045), (0.018, 1.05, 0.012), material, name=name + "_cell_v")
    for y in [-0.34, 0, 0.34]:
        add_part(root, "cube", (0, y, 0.05), (1.95, 0.018, 0.012), material, name=name + "_cell_h")
    return root


def build_tree(name, spec, material, reference_dir):
    root = composite_root(name, spec)
    leaves = make_material(name + "_leaves", {"color": [0.12, 0.34, 0.16], "roughness": 0.9}, reference_dir)
    add_part(root, "cylinder", (0, 0, 0.8), (0.16, 0.16, 0.8), material, name=name + "_trunk")
    add_part(root, "sphere", (0, 0, 1.75), (0.75, 0.75, 0.95), leaves, name=name + "_crown")
    return root


def build_object(spec, reference_dir: Path):
    name = str(spec["id"])
    kind = spec["type"]
    material = make_material(name + "_material", spec.get("material", {}), reference_dir)
    if kind == "astronaut":
        root = build_astronaut(name, spec, material, reference_dir)
    elif kind == "habitat":
        root = build_habitat(name, spec, material, reference_dir)
    elif kind == "vehicle":
        root = build_rover(name, spec, material, reference_dir)
    elif kind == "robot":
        root = build_robot(name, spec, material, reference_dir)
    elif kind == "solar_panel":
        root = build_solar_panel(name, spec, material, reference_dir)
    elif kind == "tree":
        root = build_tree(name, spec, material, reference_dir)
    elif kind == "text":
        curve = bpy.data.curves.new(name + "_text", type="FONT")
        curve.body = str(spec.get("text", ""))
        curve.extrude = 0.008
        root = bpy.data.objects.new(name, curve)
        bpy.context.collection.objects.link(root)
        root.location = spec.get("position", [0, 0, 0])
        root.scale = spec.get("scale", [1, 1, 1])
        root.rotation_euler = [math.radians(v) for v in spec.get("rotation", [0, 0, 0])]
        root.data.materials.append(material)
    else:
        root = primitive(kind, spec.get("position", [0, 0, 0]))
        root.name = name
        root.scale = spec.get("scale", [1, 1, 1])
        root.rotation_euler = [math.radians(v) for v in spec.get("rotation", [0, 0, 0])]
        root.data.materials.append(material)
        if kind == "rock":
            for polygon in root.data.polygons:
                polygon.use_smooth = True

    for keyframe in spec.get("motion", []):
        frame = int(keyframe["frame"])
        if "position" in keyframe:
            root.location = keyframe["position"]
            root.keyframe_insert(data_path="location", frame=frame)
        if "rotation" in keyframe:
            root.rotation_euler = [math.radians(v) for v in keyframe["rotation"]]
            root.keyframe_insert(data_path="rotation_euler", frame=frame)
        if "scale" in keyframe:
            root.scale = keyframe["scale"]
            root.keyframe_insert(data_path="scale", frame=frame)
    return root


def make_world(background):
    world = bpy.data.worlds.new("Chat2API Video World") if not bpy.data.worlds else bpy.data.worlds[0]
    bpy.context.scene.world = world
    world.use_nodes = True
    background_node = world.node_tree.nodes.get("Background")
    background_node.inputs["Color"].default_value = rgb(background)
    background_node.inputs["Strength"].default_value = 0.35


def add_environment(environment, seed):
    ground_color = environment.get("ground_color", [0.18, 0.18, 0.2])
    ground_mat = make_material("Lunar Ground", {"color": ground_color, "roughness": 0.98}, Path("/nonexistent"))
    bpy.ops.mesh.primitive_plane_add(size=200, location=(0, 0, -0.18))
    ground = bpy.context.object
    ground.name = "Environment Ground"
    ground.data.materials.append(ground_mat)
    rng = random.Random(seed + 71)
    crater_mat = make_material("Ground Shadow", {"color": [max(0.0, c * 0.62) for c in ground_color], "roughness": 1.0}, Path("/nonexistent"))
    for index in range(24):
        x = rng.uniform(-22, 22)
        y = rng.uniform(-22, 22)
        radius = rng.uniform(0.25, 1.4)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=16, ring_count=8, radius=1, location=(x, y, -0.13))
        crater = bpy.context.object
        crater.name = "Lunar crater %02d" % index
        crater.scale = (radius, radius * rng.uniform(0.65, 1.3), 0.07)
        crater.data.materials.append(crater_mat)
    stars = min(180, max(0, int(environment.get("star_count", 120))))
    star_mat = make_material("Starlight", {"color": [0.78, 0.86, 1.0], "emission": 1.5, "roughness": 0.2}, Path("/nonexistent"))
    for index in range(stars):
        x = rng.uniform(-48, 48)
        y = rng.uniform(18, 50)
        z = rng.uniform(5, 42)
        radius = rng.uniform(0.018, 0.045)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=8, ring_count=6, radius=radius, location=(x, y, z))
        star = bpy.context.object
        star.name = "Star %03d" % index
        star.data.materials.append(star_mat)


def add_lights(lights, reference_dir):
    for index, spec in enumerate(lights):
        kind = spec.get("type", "area").upper()
        data = bpy.data.lights.new("Video Light %02d" % index, type=kind)
        data.energy = float(spec.get("energy", 800))
        data.color = tuple(float(v) for v in spec.get("color", [1, 1, 1]))
        if kind == "AREA":
            data.shape = "DISK"
            data.size = float(spec.get("size", 4))
        obj = bpy.data.objects.new(data.name, data)
        bpy.context.collection.objects.link(obj)
        obj.location = spec.get("position", [0, -5, 10])
        if kind != "SUN":
            obj.rotation_euler = (math.radians(24), 0, math.radians(18))


def add_camera(shot, camera_motion, index):
    data = bpy.data.cameras.new("Shot Camera %02d" % index)
    camera = bpy.data.objects.new(data.name, data)
    bpy.context.collection.objects.link(camera)
    camera.location = shot["camera"]["position"]
    target_location = Vector(shot["camera"]["target"])
    data.lens = float(shot["camera"].get("focal_length", 50))
    target = bpy.data.objects.new("Shot Target %02d" % index, None)
    bpy.context.collection.objects.link(target)
    target.location = target_location
    constraint = camera.constraints.new(type="TRACK_TO")
    constraint.target = target
    constraint.track_axis = "TRACK_NEGATIVE_Z"
    constraint.up_axis = "UP_Y"

    start = int(shot["start_frame"])
    end = int(shot["end_frame"])
    start_location = Vector(shot["camera"]["position"])
    end_location = start_location.copy()
    motion = camera_motion
    if motion == "auto":
        motion = ["slow_push_in", "tracking", "orbit"][index % 3]
    if motion == "slow_push_in":
        end_location = start_location.lerp(target_location, 0.055)
    elif motion == "tracking":
        end_location.x += 0.55
    elif motion == "orbit":
        offset = start_location - target_location
        angle = 0.10
        end_location = target_location + Vector((
            offset.x * math.cos(angle) - offset.y * math.sin(angle),
            offset.x * math.sin(angle) + offset.y * math.cos(angle),
            offset.z,
        ))
    camera.location = start_location
    camera.keyframe_insert(data_path="location", frame=start)
    camera.location = end_location
    camera.keyframe_insert(data_path="location", frame=end)
    if camera.animation_data and camera.animation_data.action:
        for fcurve in camera.animation_data.action.fcurves:
            for point in fcurve.keyframe_points:
                point.interpolation = "LINEAR"
    return start, end, camera


def render(scene_spec, parameters, reference_dir: Path, output_dir: Path, frame_start=None, frame_end=None):
    scene = bpy.context.scene
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for datablocks in (bpy.data.meshes, bpy.data.curves, bpy.data.cameras, bpy.data.lights):
        for datablock in list(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)

    duration = int(parameters["duration_seconds"])
    fps = int(parameters["fps"])
    total_frames = duration * fps
    render_start = 1 if frame_start is None else int(frame_start)
    render_end = total_frames if frame_end is None else int(frame_end)
    if not 1 <= render_start <= render_end <= total_frames:
        raise RuntimeError("requested shot frame range is outside the project timeline")
    resolution = parameters["resolution"]
    long_edge = 1280 if resolution == "720p" else 1920
    ratio = parameters["aspect_ratio"]
    if ratio == "16:9":
        width, height = long_edge, int(long_edge * 9 / 16)
    elif ratio == "9:16":
        width, height = int(long_edge * 9 / 16), long_edge
    else:
        width, height = long_edge, long_edge

    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        scene.render.engine = "BLENDER_EEVEE"
    samples = {"draft": 4, "standard": 8, "high": 16}.get(parameters.get("quality", "standard"), 8)
    if hasattr(scene, "eevee"):
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = samples
        if hasattr(scene.eevee, "taa_samples"):
            scene.eevee.taa_samples = samples
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.fps = fps
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.color_depth = "8"
    scene.render.film_transparent = False
    scene.render.filepath = str(output_dir / "frame_")
    scene.frame_start = render_start
    scene.frame_end = render_end
    scene.render.use_file_extension = True
    scene.render.image_settings.compression = 20
    if hasattr(scene.render, "threads_mode"):
        scene.render.threads_mode = "FIXED"
    if hasattr(scene.render, "threads"):
        scene.render.threads = 4

    environment = scene_spec.get("environment", {})
    make_world(environment.get("background", [0.005, 0.008, 0.02]))
    add_environment(environment, int(parameters.get("seed", 0)))
    for obj in scene_spec["objects"]:
        build_object(obj, reference_dir)
    add_lights(scene_spec.get("lights", []), reference_dir)
    if not scene_spec.get("lights"):
        add_lights([
            {"type": "sun", "position": [0, -12, 18], "color": [1.0, 0.9, 0.78], "energy": 2.2, "size": 1},
            {"type": "area", "position": [2, -8, 9], "color": [0.62, 0.76, 1.0], "energy": 1200, "size": 9},
        ], reference_dir)

    cameras = []
    for index, shot in enumerate(scene_spec["shots"]):
        cameras.append(add_camera(shot, parameters.get("camera_motion", "auto"), index))
    if not cameras:
        raise RuntimeError("scene spec contains no cameras")
    scene.camera = cameras[0][2]

    def switch_camera(current_scene):
        frame = current_scene.frame_current
        for start, end, camera in cameras:
            if start <= frame <= end:
                current_scene.camera = camera
                return
        current_scene.camera = cameras[-1][2]

    bpy.app.handlers.frame_change_pre.append(switch_camera)
    scene.frame_set(render_start)
    output_dir.mkdir(parents=True, exist_ok=True)
    bpy.ops.render.render(animation=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scene-json", required=True)
    parser.add_argument("--parameters-json", required=True)
    parser.add_argument("--reference-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--frame-start", type=int)
    parser.add_argument("--frame-end", type=int)
    args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    render(
        read_json(Path(args.scene_json)),
        read_json(Path(args.parameters_json)),
        Path(args.reference_dir),
        Path(args.output_dir),
        frame_start=args.frame_start,
        frame_end=args.frame_end,
    )


if __name__ == "__main__":
    main()
