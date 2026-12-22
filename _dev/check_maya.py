"""Checks that need Maya: names kept across import and export, CUBICSPLINE
import, skinned Draco import, key reduction on export, the mesh shapes an
import makes.

Run with mayapy from the repository folder:
    mayapy _dev/check_maya.py

The Draco check is skipped when the DracoPy decoder is not installed
(`maya_glb_io.commands.install_draco()` installs it).

Prints SUCCESS at the end; raises on the first mismatch.
"""
import base64
import json
import math
import os
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "scripts")))
os.environ["MAYA_GLB_IO_OFFLINE"] = "1"

import maya.standalone  # noqa: E402

maya.standalone.initialize()

import maya.api.OpenMaya as om  # noqa: E402
from maya import cmds  # noqa: E402

from maya_glb_io import _draco, _gltf, _keys, _names, exporter, importer  # noqa: E402

OUT = tempfile.mkdtemp(prefix="glb_io_check_")
IMPORT_OPTIONS = {"skipMaterials": False, "target": "phong", "dropToFloor": False,
                  "bakeTransforms": False, "flatten": False}
FLOAT, USHORT, UINT = 5126, 5123, 5125


class Buffer(object):
    """One glTF buffer built accessor by accessor."""

    def __init__(self):
        self.data = b""
        self.views = []
        self.accessors = []

    def view(self, blob):
        while len(self.data) % 4:
            self.data += b"\x00"
        self.views.append({"buffer": 0, "byteOffset": len(self.data),
                           "byteLength": len(blob)})
        self.data += blob
        return len(self.views) - 1

    def add(self, rows, kind, component=FLOAT, minmax=False):
        flat = []
        for row in rows:
            if isinstance(row, (list, tuple)):
                flat.extend(row)
            else:
                flat.append(row)
        code = {FLOAT: "f", USHORT: "H", UINT: "I"}[component]
        accessor = {"bufferView": self.view(struct.pack("<%d%s" % (len(flat), code), *flat)),
                    "componentType": component, "count": len(rows), "type": kind}
        if minmax:
            width = len(flat) // len(rows)
            accessor["min"] = [min(flat[i::width]) for i in range(width)]
            accessor["max"] = [max(flat[i::width]) for i in range(width)]
        self.accessors.append(accessor)
        return len(self.accessors) - 1

    def bare(self, count, kind, component=FLOAT, minmax=None):
        """An accessor with no data of its own, as a Draco primitive has."""
        accessor = {"componentType": component, "count": count, "type": kind}
        if minmax:
            accessor["min"], accessor["max"] = minmax
        self.accessors.append(accessor)
        return len(self.accessors) - 1

    def finish(self, doc):
        doc["asset"] = {"version": "2.0"}
        doc["accessors"] = self.accessors
        doc["bufferViews"] = self.views
        doc["buffers"] = [{
            "byteLength": len(self.data),
            "uri": "data:application/octet-stream;base64,"
                   + base64.b64encode(self.data).decode("ascii"),
        }]
        return doc


def write(name, doc):
    path = os.path.join(OUT, name)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, ensure_ascii=False)
    return path


def read(path):
    with open(path, "rb") as handle:
        return _gltf.loads(handle.read(), base_dir=os.path.dirname(path))


def close(a, b, tolerance=1e-4):
    return abs(a - b) <= tolerance


def triangle(buffer):
    positions = buffer.add([(0, 0, 0), (1, 0, 0), (0, 1, 0)], "VEC3", minmax=True)
    indices = buffer.add([0, 1, 2], "SCALAR", UINT)
    return {"attributes": {"POSITION": positions}, "indices": indices}


# ---------------------------------------------------------------------------

def check_names():
    cmds.file(new=True, force=True)
    buffer = Buffer()
    prim = triangle(buffer)
    prim["material"] = 0
    wanted = ["Root.001", "ルート", "mixamorig:Hips", "plain", "Left Arm"]
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {"name": wanted[0], "mesh": 0, "children": [1, 2, 3, 4]},
            {"name": wanted[1], "translation": [1, 0, 0]},
            {"name": wanted[2], "translation": [2, 0, 0]},
            {"name": wanted[3], "translation": [3, 0, 0]},
            {"name": wanted[4], "translation": [4, 0, 0]},
        ],
        "meshes": [{"name": "Mesh.001", "primitives": [prim]}],
        "materials": [{"name": "Mat 1", "pbrMetallicRoughness": {}}],
    })
    tops = importer.import_file(write("names.gltf", doc), dict(IMPORT_OPTIONS))
    assert tops, "nothing imported"
    root = tops[0]
    assert _names.short_name(root) == "Root_001", root
    assert _names.original(root) == "Root.001"
    plain = [n for n in cmds.listRelatives(root, children=True, fullPath=True, type="transform")
             if _names.short_name(n) == "plain"]
    assert plain and not cmds.attributeQuery("gltfName", node=plain[0], exists=True), \
        "a name Maya kept needs no attribute"

    out = os.path.join(OUT, "names_out.gltf")
    exporter.export_nodes([root], out, {"format": "gltf", "exportAnimation": False})
    back = read(out).doc
    names = [n.get("name") for n in back["nodes"]]
    assert sorted(names) == sorted(wanted), names
    assert [m.get("name") for m in back["materials"]] == ["Mat 1"], back["materials"]

    # A renamed node and a duplicate export under their Maya names.
    arm = [n for n in cmds.listRelatives(root, children=True, fullPath=True)
           if _names.short_name(n) == "Left_Arm"][0]
    copy = cmds.duplicate(arm)[0]
    cmds.rename(arm, "upperArm")
    exporter.export_nodes([root], out, {"format": "gltf", "exportAnimation": False})
    names = [n.get("name") for n in read(out).doc["nodes"]]
    assert "Left Arm" not in names and "upperArm" in names, names
    assert _names.short_name(copy) in names, names

    # The default import collapses a pass-through parent: its name must not
    # land on the child that takes its place.
    cmds.file(new=True, force=True)
    buffer = Buffer()
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "Wrapper Node", "children": [1]},
                  {"name": "Child.A", "mesh": 0}],
        "meshes": [{"primitives": [triangle(buffer)]}],
    })
    options = dict(IMPORT_OPTIONS)
    del options["flatten"]
    tops = importer.import_file(write("collapse.gltf", doc), options)
    assert [_names.short_name(top) for top in tops] == ["Child_A"], tops
    assert _names.original(tops[0]) == "Child.A", _names.original(tops[0])
    assert exporter.written_name(tops[0]) == "Child.A"
    print("names ok")


def check_target_names():
    cmds.file(new=True, force=True)
    buffer = Buffer()
    prim = triangle(buffer)
    prim["targets"] = [
        {"POSITION": buffer.add([(0, 0, 1), (0, 0, 0), (0, 0, 0)], "VEC3", minmax=True)},
        {"POSITION": buffer.add([(0, 0, 0), (0, 0, 1), (0, 0, 0)], "VEC3", minmax=True)},
    ]
    wanted = ["Smile Wide", "blink"]
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "face", "mesh": 0}],
        "meshes": [{"primitives": [prim], "weights": [0, 0],
                    "extras": {"targetNames": wanted}}],
    })
    tops = importer.import_file(write("targets.gltf", doc), dict(IMPORT_OPTIONS))
    shapes = cmds.ls(type="blendShape")
    assert len(shapes) == 1, shapes
    assert _names.target_names(shapes[0]) == {"Smile_Wide": "Smile Wide"}, \
        _names.target_names(shapes[0])
    out = os.path.join(OUT, "targets_out.gltf")
    exporter.export_nodes(tops, out, {"format": "gltf", "exportAnimation": False})
    mesh = read(out).doc["meshes"][0]
    assert mesh.get("extras", {}).get("targetNames") == wanted, mesh.get("extras")
    print("target names ok")


def hermite(s, d, p0, m0, p1, m1):
    return ((2 * s**3 - 3 * s**2 + 1) * p0 + (s**3 - 2 * s**2 + s) * d * m0
            + (-2 * s**3 + 3 * s**2) * p1 + (s**3 - s**2) * d * m1)


def check_cubic():
    cmds.file(new=True, force=True)
    cmds.currentUnit(time="ntsc")
    fps = 30.0
    buffer = Buffer()
    prim = triangle(buffer)
    times = buffer.add([0.0, 2.0], "SCALAR", minmax=True)
    # in-tangent, value, out-tangent per key
    move = [(0, 0, 0), (1, 0, 0), (3, 1, 0), (-2, 0, 0), (4, 2, 0), (0, 0, 0)]
    grow = [(0, 0, 0), (1, 1, 1), (0, 2, 0), (0, -1, 0), (1, 3, 1), (0, 0, 0)]
    half = math.sqrt(0.5)
    turn = [(0, 0, 0, 0), (0, 0, 0, 1), (0, 0.6, 0, 0),
            (0, 0.2, 0, 0), (0, half, 0, half), (0, 0, 0, 0)]
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "mover", "mesh": 0}],
        "meshes": [{"primitives": [prim]}],
        "animations": [{"name": "curve", "samplers": [
            {"input": times, "output": buffer.add(move, "VEC3"),
             "interpolation": "CUBICSPLINE"},
            {"input": times, "output": buffer.add(grow, "VEC3"),
             "interpolation": "CUBICSPLINE"},
            {"input": times, "output": buffer.add(turn, "VEC4"),
             "interpolation": "CUBICSPLINE"},
        ], "channels": [
            {"sampler": 0, "target": {"node": 0, "path": "translation"}},
            {"sampler": 1, "target": {"node": 0, "path": "scale"}},
            {"sampler": 2, "target": {"node": 0, "path": "rotation"}},
        ]}],
    })
    tops = importer.import_file(write("cubic.gltf", doc), dict(IMPORT_OPTIONS))
    node = tops[0]
    unit = 100.0  # the scene is in centimetres, the file in metres
    for s in (0.25, 0.5, 0.75):
        frame = s * 2.0 * fps
        want_x = hermite(s, 2.0, 1, 3, 4, -2) * unit
        want_y = hermite(s, 2.0, 0, 1, 2, 0) * unit
        got_x = cmds.getAttr(node + ".translateX", time=frame)
        got_y = cmds.getAttr(node + ".translateY", time=frame)
        assert close(got_x, want_x, 1e-3) and close(got_y, want_y, 1e-3), \
            (s, got_x, want_x, got_y, want_y)
        want_s = hermite(s, 2.0, 1, 2, 3, -1)
        got_s = cmds.getAttr(node + ".scaleY", time=frame)
        assert close(got_s, want_s), (s, got_s, want_s)
        assert close(cmds.getAttr(node + ".scaleX", time=frame), 1.0)

    # Rotation: one key per frame, each on the spline.
    keys = cmds.keyframe(node, attribute="rotateY", query=True, timeChange=True)
    assert len(keys) == 61, len(keys)
    for s in (0.25, 0.5, 0.75):
        y = hermite(s, 2.0, 0, 0.6, half, 0.2)
        w = hermite(s, 2.0, 1, 0, half, 0)
        want = math.degrees(2.0 * math.atan2(y, w))
        got = cmds.getAttr(node + ".rotateY", time=s * 2.0 * fps)
        assert close(got, want, 1e-3), (s, got, want)
    print("cubic ok")


def check_cubic_weights():
    """A CUBICSPLINE `weights` output is, per key, the in-tangents of every
    target, then the values, then the out-tangents."""
    cmds.file(new=True, force=True)
    cmds.currentUnit(time="ntsc")
    fps = 30.0
    buffer = Buffer()
    prim = triangle(buffer)
    prim["targets"] = [
        {"POSITION": buffer.add([(0, 0, 1), (0, 0, 0), (0, 0, 0)], "VEC3", minmax=True)},
        {"POSITION": buffer.add([(0, 0, 0), (0, 0, 1), (0, 0, 0)], "VEC3", minmax=True)},
    ]
    times = buffer.add([0.0, 2.0], "SCALAR", minmax=True)
    output = [0, 0, 0, 1, 1.5, -0.5,
              0.5, 0, 1, 0.25, 0, 0]
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "face", "mesh": 0}],
        "meshes": [{"primitives": [prim], "weights": [0, 0]}],
        "animations": [{"name": "talk", "samplers": [
            {"input": times, "output": buffer.add(output, "SCALAR"),
             "interpolation": "CUBICSPLINE"},
        ], "channels": [{"sampler": 0, "target": {"node": 0, "path": "weights"}}]}],
    })
    importer.import_file(write("cubic_weights.gltf", doc), dict(IMPORT_OPTIONS))
    shapes = cmds.ls(type="blendShape")
    assert len(shapes) == 1, shapes
    for s in (0.0, 0.25, 0.5, 0.75, 1.0):
        frame = s * 2.0 * fps
        first = cmds.getAttr(shapes[0] + ".weight[0]", time=frame)
        second = cmds.getAttr(shapes[0] + ".weight[1]", time=frame)
        want_first = hermite(s, 2.0, 0, 1.5, 1, 0.5)
        want_second = hermite(s, 2.0, 1, -0.5, 0.25, 0)
        assert close(first, want_first, 1e-3) and close(second, want_second, 1e-3), \
            (s, first, want_first, second, want_second)
    print("cubic weights ok")


def check_skin_names():
    """Joints and a skinned mesh keep their glTF names through import and export."""
    cmds.file(new=True, force=True)
    buffer = Buffer()
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 2, 0), (1, 2, 0)]
    faces = [0, 1, 2, 2, 1, 3, 2, 3, 4, 4, 3, 5]
    joints = [(0, 1, 0, 0)] * 6
    weights = [(1, 0, 0, 0), (0.9, 0.1, 0, 0), (0.5, 0.5, 0, 0),
               (0.4, 0.6, 0, 0), (0.2, 0.8, 0, 0), (0, 1, 0, 0)]
    identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    up = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, -1, 0, 1)
    prim = {
        "attributes": {
            "POSITION": buffer.add(points, "VEC3", minmax=True),
            "JOINTS_0": buffer.add(joints, "VEC4", USHORT),
            "WEIGHTS_0": buffer.add(weights, "VEC4"),
        },
        "indices": buffer.add(faces, "SCALAR", UINT),
    }
    wanted = ["Body Mesh", "mixamorig:Hips", "Bone.001"]
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": wanted[0], "mesh": 0, "skin": 0},
            {"name": wanted[1], "children": [2]},
            {"name": wanted[2], "translation": [0, 1, 0]},
        ],
        "meshes": [{"primitives": [prim]}],
        "skins": [{"joints": [1, 2], "inverseBindMatrices": buffer.add([identity, up], "MAT4")}],
    })
    for name, options in (("skin_names", dict(IMPORT_OPTIONS)),
                          ("skin_names_default", {"skipMaterials": True})):
        cmds.file(new=True, force=True)
        importer.import_file(write(name + ".gltf", doc), dict(options))
        found = {}
        for node in cmds.ls(type="transform", long=True):
            if cmds.attributeQuery("gltfName", node=node, exists=True):
                found[_names.short_name(node)] = exporter.written_name(node)
        assert found == {"Body_Mesh": "Body Mesh", "mixamorig_Hips": "mixamorig:Hips",
                         "Bone_001": "Bone.001"}, (name, found)
        assert cmds.nodeType("Bone_001") == "joint" and cmds.ls(type="skinCluster"), name
        out = os.path.join(OUT, name + "_out.gltf")
        tops = cmds.ls("Body_Mesh", "mixamorig_Hips", long=True)
        exporter.export_nodes(tops, out, {"format": "gltf", "exportAnimation": False})
        back = read(out).doc
        names = [n.get("name") for n in back["nodes"]]
        assert sorted(names) == sorted(wanted), (name, names)
        skin_joints = [back["nodes"][i]["name"] for i in back["skins"][0]["joints"]]
        assert sorted(skin_joints) == sorted(wanted[1:]), (name, skin_joints)
    print("skin names ok")


def check_draco():
    if not _draco.dracopy_available():
        print("draco SKIPPED: DracoPy is not installed")
        return
    import DracoPy
    import numpy

    cmds.file(new=True, force=True)
    points = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 2, 0), (1, 2, 0)]
    faces = [(0, 1, 2), (2, 1, 3), (2, 3, 4), (4, 3, 5)]
    joints = [(0, 1, 0, 0)] * 6
    weights = [(1, 0, 0, 0), (0.9, 0.1, 0, 0), (0.5, 0.5, 0, 0),
               (0.4, 0.6, 0, 0), (0.2, 0.8, 0, 0), (0, 1, 0, 0)]
    stream = DracoPy.encode(
        numpy.array(points, dtype=numpy.float32),
        numpy.array(faces, dtype=numpy.uint32),
        quantization_bits=14,
        generic_attributes={
            3: numpy.array(joints, dtype=numpy.uint16),
            4: numpy.array(weights, dtype=numpy.float32),
        },
    )
    position_id = None
    decoded = DracoPy.decode(stream)
    for attribute in decoded.attributes:
        if attribute["attribute_type"] == 0:
            position_id = attribute["unique_id"]
    assert position_id is not None

    buffer = Buffer()
    stream_view = buffer.view(stream)
    identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    up = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, -1, 0, 1)
    bind = buffer.add([identity, up], "MAT4")
    prim = {
        "attributes": {
            "POSITION": buffer.bare(6, "VEC3", minmax=([0, 0, 0], [1, 2, 0])),
            "JOINTS_0": buffer.bare(6, "VEC4", USHORT),
            "WEIGHTS_0": buffer.bare(6, "VEC4"),
        },
        "indices": buffer.bare(12, "SCALAR", UINT),
        "extensions": {"KHR_draco_mesh_compression": {
            "bufferView": stream_view,
            "attributes": {"POSITION": position_id, "JOINTS_0": 3, "WEIGHTS_0": 4},
        }},
    }
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "body", "mesh": 0, "skin": 0},
            {"name": "hip", "children": [2]},
            {"name": "spine", "translation": [0, 1, 0]},
        ],
        "meshes": [{"primitives": [prim]}],
        "skins": [{"joints": [1, 2], "inverseBindMatrices": bind}],
        "extensionsUsed": ["KHR_draco_mesh_compression"],
        "extensionsRequired": ["KHR_draco_mesh_compression"],
    })
    importer.import_file(write("draco_skin.gltf", doc), dict(IMPORT_OPTIONS))
    clusters = cmds.ls(type="skinCluster")
    assert len(clusters) == 1, "the Draco mesh was not skinned: %s" % clusters
    shape = cmds.skinCluster(clusters[0], query=True, geometry=True)[0]
    assert cmds.polyEvaluate(shape, vertex=True) == 6
    hip = cmds.ls("hip", type="joint")[0]
    by_place = {}
    for point, row in zip(points, weights):
        by_place[(point[0], point[1])] = row[0]
    for index in range(6):
        place = cmds.pointPosition("%s.vtx[%d]" % (shape, index), world=True)
        want = by_place[(round(place[0] / 100.0), round(place[1] / 100.0))]
        got = cmds.skinPercent(clusters[0], "%s.vtx[%d]" % (shape, index),
                               query=True, transform=hip)
        assert close(got, want, 1e-3), (index, place, got, want)
    print("draco ok")


def check_reduce_keys():
    cmds.file(new=True, force=True)
    cmds.currentUnit(time="ntsc")
    cmds.playbackOptions(minTime=0, maxTime=60, animationStartTime=0, animationEndTime=60)
    cube = cmds.polyCube(name="box")[0]
    # A straight move, then a hold, and an eased turn.
    cmds.setKeyframe(cube, attribute="translateX", time=0, value=0)
    cmds.setKeyframe(cube, attribute="translateX", time=30, value=300)
    cmds.setKeyframe(cube, attribute="translateX", time=60, value=300)
    cmds.keyTangent(cube, attribute="translateX", itt="linear", ott="linear")
    cmds.setKeyframe(cube, attribute="rotateY", time=0, value=0)
    cmds.setKeyframe(cube, attribute="rotateY", time=60, value=170)
    cmds.keyTangent(cube, attribute="rotateY", itt="flat", ott="flat")

    def channels(path):
        gltf = read(path)
        found = {}
        for channel in gltf.read_animations()[0].channels:
            found[channel.path] = (channel.times, channel.values)
        return found

    full_path = os.path.join(OUT, "keys_full.glb")
    thin_path = os.path.join(OUT, "keys_thin.glb")
    base = {"format": "glb", "frameRange": (0, 60)}
    exporter.export_nodes([cube], full_path, dict(base, reduceKeys=False))
    exporter.export_nodes([cube], thin_path, dict(base, reduceKeys=True))
    full = channels(full_path)
    thin = channels(thin_path)
    assert len(full["translation"][0]) == 61 and len(full["rotation"][0]) == 61
    assert len(thin["translation"][0]) == 3, thin["translation"][0]
    assert 3 < len(thin["rotation"][0]) < 61, len(thin["rotation"][0])
    assert os.path.getsize(thin_path) < os.path.getsize(full_path)

    # What a player computes from the kept keys is what every frame held.
    for path, quaternions in (("translation", False), ("rotation", True)):
        times, rows = thin[path]
        for time, row in zip(*full[path]):
            after = next(i for i, t in enumerate(times) if t >= time - 1e-6)
            before = max(after - 1, 0)
            span = times[after] - times[before]
            s = (time - times[before]) / span if span > 0 else 0.0
            if quaternions:
                guess = _keys.slerp(tuple(rows[before]), tuple(rows[after]), s)
                assert _keys.angle_between(guess, tuple(row)) < 2e-4, (path, time)
            else:
                guess = _keys.lerp(tuple(rows[before]), tuple(rows[after]), s)
                assert max(abs(a - b) for a, b in zip(guess, row)) < 2e-5, (path, time)
    print("reduce keys ok: %d -> %d rotation keys, %d -> %d bytes" % (
        len(full["rotation"][0]), len(thin["rotation"][0]),
        os.path.getsize(full_path), os.path.getsize(thin_path)))


def check_missing_texture():
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box")[0]
    shader = cmds.shadingNode("lambert", asShader=True, name="paint")
    group = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name="paintSG")
    cmds.connectAttr(shader + ".outColor", group + ".surfaceShader")
    texture = cmds.shadingNode("file", asTexture=True, name="gone")
    lost = os.path.join(OUT, "not_there.png").replace("\\", "/")
    cmds.setAttr(texture + ".fileTextureName", lost, type="string")
    cmds.connectAttr(texture + ".outColor", shader + ".color")
    cmds.sets(cube, edit=True, forceElement=group)
    for name, options in (("lost.glb", {"format": "glb", "embedTextures": True}),
                          ("lost.gltf", {"format": "gltf", "embedTextures": False})):
        out = os.path.join(OUT, name)
        result = exporter.export_nodes([cube], out, dict(options, exportAnimation=False))
        assert [os.path.basename(p) for p in result["missing_textures"]] == ["not_there.png"], result
        doc = read(out).doc
        assert not doc.get("images") and len(doc["meshes"]) == 1, doc.get("images")
    print("missing texture ok")


def check_uv_sets():
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box")[0]
    cmds.polyUVSet(cube, create=True, uvSet="lightmap")
    cmds.polyProjection(cube + ".f[*]", type="Planar", md="x", uvSetName="lightmap")
    out = os.path.join(OUT, "uv_sets.glb")
    exporter.export_nodes([cube], out, {"format": "glb", "exportAnimation": False})
    gltf = read(out)
    attrs = gltf.doc["meshes"][0]["primitives"][0]["attributes"]
    assert "TEXCOORD_1" in attrs, attrs
    first = gltf.read_accessor(attrs["TEXCOORD_0"])
    second = gltf.read_accessor(attrs["TEXCOORD_1"])
    assert len(first) == len(second) and first != second, (first[:3], second[:3])
    print("uv sets ok")


def shading(name, color):
    shader = cmds.shadingNode("lambert", asShader=True, name=name)
    cmds.setAttr(shader + ".color", *color, type="double3")
    group = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=name + "SG")
    cmds.connectAttr(shader + ".outColor", group + ".surfaceShader")
    return group


def exported(nodes, name):
    out = os.path.join(OUT, name)
    exporter.export_nodes(nodes, out, {"format": "glb", "exportAnimation": False})
    return read(out)


def check_face_materials():
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box", constructionHistory=False)[0]
    cmds.sets(cube + ".f[0:2]", edit=True, forceElement=shading("red", (1, 0, 0)))
    cmds.sets(cube + ".f[3:5]", edit=True, forceElement=shading("blue", (0, 0, 1)))
    doc = exported([cube], "face_materials.glb").doc
    prims = doc["meshes"][0]["primitives"]
    assert sorted(p["material"] for p in prims) == [0, 1], prims
    assert sorted(m["name"] for m in doc["materials"]) == ["blue", "red"], doc["materials"]

    cmds.file(new=True, force=True)
    bare = cmds.polyCube(name="bare", constructionHistory=False)[0]
    cmds.sets(cmds.listRelatives(bare, shapes=True), edit=True, remove="initialShadingGroup")
    doc = exported([bare], "no_material.glb").doc
    prims = doc["meshes"][0]["primitives"]
    assert len(prims) == 1 and "material" not in prims[0] and not doc.get("materials"), doc
    print("face materials ok")


def check_colors():
    """COLOR_0 is the current colour set; an unpainted corner is white."""
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box", constructionHistory=False)[0]
    cmds.polyColorSet(cube, create=True, colorSet="first")
    cmds.polyColorPerVertex(cube + ".f[*]", rgb=(1, 0, 0), alpha=1)
    cmds.polyColorSet(cube, create=True, colorSet="second")
    cmds.polyColorSet(cube, currentColorSet=True, colorSet="second")
    cmds.polyColorPerVertex(cube + ".vtx[0:3]", rgb=(0.2, 0.4, 0.6), alpha=1)
    gltf = exported([cube], "colors.glb")
    attrs = gltf.doc["meshes"][0]["primitives"][0]["attributes"]
    found = {tuple(round(c, 3) for c in color) for color in gltf.read_accessor(attrs["COLOR_0"])}
    assert found == {(0.2, 0.4, 0.6, 1.0), (1.0, 1.0, 1.0, 1.0)}, found
    accessor = gltf.doc["accessors"][attrs["COLOR_0"]]
    assert accessor["componentType"] == USHORT and accessor["normalized"], accessor
    print("colors ok")


def check_material_colours():
    """A lambert that looks #c82828 leaves as the linear Rec.709 value of that
    colour and comes back as the stored one; with the rendering space already
    Rec.709 the stored value is written as it is."""
    def encode(v):
        return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055

    def decode(v):
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    def box_with(color, space):
        cmds.file(new=True, force=True)
        cmds.colorManagementPrefs(edit=True, cmEnabled=True)
        cmds.colorManagementPrefs(edit=True, renderingSpaceName=space)
        cube = cmds.polyCube(name="box", constructionHistory=False)[0]
        group = shading("paint", color)
        cmds.sets(cube, edit=True, forceElement=group)
        cmds.setAttr("paint.incandescence", *color, type="double3")
        return cube

    def factors(cube, name):
        mat = exported([cube], name).doc["materials"][0]
        return mat["pbrMetallicRoughness"]["baseColorFactor"], mat["emissiveFactor"]

    screen = [0xC8 / 255, 0x28 / 255, 0x28 / 255]
    acescg = [sum(r * decode(c) for r, c in zip(row, screen)) for row in (
        (0.6130974024, 0.3395231462, 0.0473794514),
        (0.0701937225, 0.9163538791, 0.0134523985),
        (0.0206155929, 0.1095697729, 0.8698146342))]
    base, emissive = factors(box_with(acescg, "ACEScg"), "paint_aces.glb")
    assert all(abs(encode(v) - c) <= 1 / 255 for v, c in zip(base, screen)), base
    assert all(abs(encode(v) - c) <= 1 / 255 for v, c in zip(emissive, screen)), emissive

    cmds.file(new=True, force=True)
    cmds.colorManagementPrefs(edit=True, renderingSpaceName="ACEScg")
    importer.import_file(os.path.join(OUT, "paint_aces.glb"), dict(IMPORT_OPTIONS))
    shader = cmds.ls("*paint*", type="phong")[0]
    got = cmds.getAttr(shader + ".color")[0]
    assert all(close(a, b) for a, b in zip(got, acescg)), (got, acescg)

    base, emissive = factors(box_with(acescg, "scene-linear Rec.709-sRGB"), "paint_709.glb")
    assert all(close(a, b, 1e-5) for a, b in zip(base, acescg)), base

    # A map in the colour slot: glTF multiplies it by the factor, so that is white.
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    image = os.path.join(OUT, "paint.png")
    with open(image, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\x00\xc8\x28\x28"))
                     + chunk(b"IEND", b""))
    cube = box_with(acescg, "ACEScg")
    texture = cmds.shadingNode("file", asTexture=True, name="paintMap")
    cmds.setAttr(texture + ".fileTextureName", image.replace("\\", "/"), type="string")
    cmds.connectAttr(texture + ".outColor", "paint.color", force=True)
    pbr = exported([cube], "paint_map.glb").doc["materials"][0]["pbrMetallicRoughness"]
    assert "baseColorTexture" in pbr and "baseColorFactor" not in pbr, pbr
    print("material colours ok")


def corners(gltf, prim):
    """(position, normal) of each triangle corner, triangle by triangle."""
    attrs = prim["attributes"]
    positions = gltf.read_accessor(attrs["POSITION"])
    normals = gltf.read_accessor(attrs["NORMAL"])
    indices = gltf.read_accessor(prim["indices"])
    rows = [(positions[i], normals[i]) for i in indices]
    return [rows[i:i + 3] for i in range(0, len(rows), 3)]


def flat(triangle):
    (a, _), (b, _), (c, _) = triangle
    u = [b[i] - a[i] for i in range(3)]
    v = [c[i] - a[i] for i in range(3)]
    face = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    size = math.sqrt(sum(x * x for x in face))
    return all(sum(n[i] * face[i] for i in range(3)) / size > 0.999 for _, n in triangle)


def check_normals():
    """Normals are the face corners' own: hard edges stay hard, set normals stay."""
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box", constructionHistory=False)[0]
    gltf = exported([cube], "hard.glb")
    triangles = corners(gltf, gltf.doc["meshes"][0]["primitives"][0])
    assert len(triangles) == 12 and all(flat(t) for t in triangles), triangles
    attrs = gltf.doc["meshes"][0]["primitives"][0]["attributes"]
    assert "TANGENT" not in attrs, "engines compute tangents themselves"

    cmds.file(new=True, force=True)
    plane = cmds.polyPlane(name="tilted", subdivisionsX=2, subdivisionsY=2,
                           constructionHistory=False)[0]
    cmds.polyNormalPerVertex(plane + ".vtx[*]", xyz=(0.6, 0.8, 0.0))
    gltf = exported([plane], "set_normals.glb")
    found = {tuple(round(x, 4) for x in n)
             for t in corners(gltf, gltf.doc["meshes"][0]["primitives"][0]) for _, n in t}
    assert found == {(0.6, 0.8, 0.0)}, found
    print("normals ok")


def check_shapes():
    """Every shape of a transform is written, each skinned shape on its own joints."""
    cmds.file(new=True, force=True)
    body = cmds.polyCube(name="body", constructionHistory=False)[0]
    extra = cmds.polySphere(name="extra", subdivisionsX=8, subdivisionsY=6,
                            constructionHistory=False)[0]
    cmds.parent(cmds.listRelatives(extra, shapes=True, fullPath=True)[0], body,
                shape=True, relative=True)
    cmds.delete(extra)
    cube_shape, sphere_shape = cmds.listRelatives(body, shapes=True, fullPath=True)
    smile = cmds.polySphere(name="smile", subdivisionsX=8, subdivisionsY=6,
                            constructionHistory=False)[0]
    cmds.move(0, 5, 0, smile + ".vtx[0]", relative=True)
    cmds.blendShape(smile, sphere_shape)
    cmds.delete(smile)
    for name, shape in (("left", cube_shape), ("right", sphere_shape)):
        cmds.select(clear=True)
        cmds.joint(name=name)
        cmds.skinCluster(name, shape, toSelectedBones=True)
    gltf = exported(cmds.ls(body, "left", "right", long=True), "two_shapes.glb")
    doc = gltf.doc
    skinned = [n for n in doc["nodes"] if n.get("name") == "body"][0]
    joint_names = [doc["nodes"][i]["name"] for i in doc["skins"][skinned["skin"]]["joints"]]
    used = {}
    for prim in doc["meshes"][skinned["mesh"]]["primitives"]:
        attrs = prim["attributes"]
        names = set()
        for joints, weights in zip(gltf.read_accessor(attrs["JOINTS_0"]),
                                   gltf.read_accessor(attrs["WEIGHTS_0"])):
            names.update(joint_names[j] for j, w in zip(joints, weights) if w > 0)
        used[len(gltf.read_accessor(prim["indices"])) // 3] = names
        assert len(prim.get("targets", [])) == 1, "every primitive needs the morph target"
    assert used == {12: {"left"}, 80: {"right"}}, used
    print("shapes ok")


def check_instances():
    """Instances share one mesh, unless an instance has its own materials."""
    cmds.file(new=True, force=True)
    first = cmds.polyCube(name="first", constructionHistory=False)[0]
    copies = [cmds.instance(first, name=name)[0] for name in ("second", "third")]
    group = cmds.group(first, *copies, name="row")
    doc = exported([group], "instances.glb").doc
    with_mesh = [n["mesh"] for n in doc["nodes"] if "mesh" in n]
    assert len(with_mesh) == 3 and len(doc["meshes"]) == 1, doc["nodes"]

    third_shape = cmds.listRelatives("|row|third", shapes=True, fullPath=True)[0]
    cmds.sets(third_shape, edit=True, forceElement=shading("red", (1, 0, 0)))
    doc = exported([group], "instances_red.glb").doc
    meshes = {n["name"]: n["mesh"] for n in doc["nodes"] if "mesh" in n}
    assert meshes["first"] == meshes["second"] != meshes["third"], meshes
    assert len(doc["meshes"]) == 2, doc["meshes"]
    print("instances ok")


def check_weld():
    """Corners that agree share a vertex; each keeps its Maya vertex's skin
    weights and morph delta."""
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="box", constructionHistory=False)[0]
    target = cmds.duplicate(cube, name="wide")[0]
    for index in range(8):
        cmds.move(index, 0, 0, "%s.vtx[%d]" % (target, index), relative=True)
    cmds.blendShape(target, cube)
    cmds.delete(target)
    cmds.select(clear=True)
    cmds.joint(name="low", position=(0, -1, 0))
    cmds.joint(name="high", position=(0, 1, 0))
    skin = cmds.skinCluster("low", "high", cube, toSelectedBones=True)[0]
    for index in range(8):
        cmds.skinPercent(skin, "%s.vtx[%d]" % (cube, index),
                         transformValue=[("high", index / 7.0), ("low", 1 - index / 7.0)])
    by_place = {}
    for index in range(8):
        place = cmds.pointPosition("%s.vtx[%d]" % (cube, index), local=True)
        by_place[tuple(round(x / 100.0, 4) for x in place)] = index

    gltf = exported(cmds.ls(cube, "low", long=True), "weld.glb")
    doc = gltf.doc
    node = [n for n in doc["nodes"] if n.get("name") == "box"][0]
    joint_names = [doc["nodes"][i]["name"] for i in doc["skins"][node["skin"]]["joints"]]
    prim = doc["meshes"][node["mesh"]]["primitives"][0]
    attrs = prim["attributes"]
    positions = gltf.read_accessor(attrs["POSITION"])
    assert len(positions) == 24 and len(gltf.read_accessor(prim["indices"])) == 36, \
        len(positions)
    rows = zip(positions, gltf.read_accessor(attrs["JOINTS_0"]),
               gltf.read_accessor(attrs["WEIGHTS_0"]),
               gltf.read_accessor(prim["targets"][0]["POSITION"]))
    for position, joints, weights, delta in rows:
        index = by_place[tuple(round(x, 4) for x in position)]
        high = sum(w for j, w in zip(joints, weights) if joint_names[j] == "high")
        assert close(high, index / 7.0, 1e-4), (index, joints, weights)
        assert close(delta[0], index / 100.0) and close(delta[1], 0.0), (index, delta)

    # A smooth mesh needs one vertex per UV point.
    cmds.file(new=True, force=True)
    sphere = cmds.polySphere(name="ball", constructionHistory=False)[0]
    cmds.polySoftEdge(sphere, angle=180, constructionHistory=False)
    gltf = exported([sphere], "smooth.glb")
    count = gltf.doc["accessors"][
        gltf.doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]["count"]
    assert count == cmds.polyEvaluate(sphere, uvcoord=True), count
    print("weld ok")


def skinned_box(case):
    """A tall box with a morph target on three joints, bound (or left) off the
    origin the way `case` says; frame 1 is the bind pose, frame 10 is bent."""
    cmds.file(new=True, force=True)
    cmds.currentUnit(linear="m" if case == "metres" else "cm")
    cmds.playbackOptions(minTime=1, maxTime=10)
    body = cmds.polyCube(name="body", height=4, subdivisionsHeight=4,
                         constructionHistory=False)[0]
    wide = cmds.duplicate(body, name="wide")[0]
    cmds.move(1, 0.5, 0.25, wide + ".vtx[0:1]", relative=True)
    blend = cmds.blendShape(wide, body)[0]
    cmds.delete(wide)
    if case in ("translated", "metres", "moved_back"):
        cmds.move(3, 1, 0, body)
    if case == "rotated":
        cmds.rotate(30, 0, 40, body)
    if case == "scaled":
        cmds.scale(2, 1, 0.5, body)
    if case == "mirrored":
        cmds.move(3, 0, 0, body)
        cmds.scale(-1, 1, 1, body)
    if case == "holds_a_node":
        cmds.move(3, 0, 0, body)
        cmds.group(empty=True, name="tag", parent=body)
        cmds.xform("tag", worldSpace=True, translation=(1, 2, 3))
    cmds.select(clear=True)
    joints = [cmds.joint(name="j%d" % i, position=(0, y, 0))
              for i, y in enumerate((-2, 0, 2))]
    if case == "rig":
        cmds.group(body, joints[0], name="rig")
        cmds.move(3, 0, 0, "rig")
        cmds.rotate(0, 25, 0, "rig")
    cmds.skinCluster(joints, body, toSelectedBones=True)
    cmds.setKeyframe(joints[1] + ".rotateZ", time=1, value=0)
    cmds.setKeyframe(joints[1] + ".rotateZ", time=10, value=70)
    if case == "moved_back":
        for axis in "XY":
            cmds.setAttr(body + ".translate" + axis, lock=False)
            cmds.setAttr(body + ".translate" + axis, 0)
    cmds.currentTime(1)
    return body, joints[0], blend


def world_points(node):
    """World vertex positions in centimetres."""
    selection = om.MSelectionList()
    selection.add(node)
    path = selection.getDagPath(0)
    path.extendToShape()
    return [(p.x, p.y, p.z) for p in om.MFnMesh(path).getPoints(om.MSpace.kWorld)]


def same_points(got, want):
    def farthest(a, b):
        return max(min(math.dist(p, q) for q in b) for p in a)
    return max(farthest(got, want), farthest(want, got))


def transform_point(matrix, point):
    """A row vector times a row-major 4x4, which is how glTF's flat list reads."""
    x, y, z = point
    return tuple(x * matrix[i] + y * matrix[4 + i] + z * matrix[8 + i] + matrix[12 + i]
                 for i in range(3))


def skinned_points(gltf, frame, weight):
    """The vertices of the skinned mesh in centimetres, deformed the way an
    engine does it: morph target, then joints as animated at `frame`."""
    doc = gltf.doc
    nodes = [dict(node) for node in doc["nodes"]]
    animation = doc["animations"][0]
    for channel in animation["channels"]:
        sampler = animation["samplers"][channel["sampler"]]
        times = gltf.read_accessor(sampler["input"])
        values = gltf.read_accessor(sampler["output"])
        index = min(range(len(times)), key=lambda i: abs(times[i] - frame / 24.0))
        assert close(times[index], frame / 24.0), (frame, times)
        nodes[channel["target"]["node"]][channel["target"]["path"]] = values[index]
    parents = {child: i for i, node in enumerate(nodes)
               for child in node.get("children", [])}

    def world(index):
        node = nodes[index]
        x, y, z, w = node.get("rotation", (0, 0, 0, 1))
        sx, sy, sz = node.get("scale", (1, 1, 1))
        tx, ty, tz = node.get("translation", (0, 0, 0))
        local = om.MMatrix([
            sx * (1 - 2 * (y * y + z * z)), sx * 2 * (x * y + z * w), sx * 2 * (x * z - y * w), 0,
            sy * 2 * (x * y - z * w), sy * (1 - 2 * (x * x + z * z)), sy * 2 * (y * z + x * w), 0,
            sz * 2 * (x * z + y * w), sz * 2 * (y * z - x * w), sz * (1 - 2 * (x * x + y * y)), 0,
            tx, ty, tz, 1])
        return local * world(parents[index]) if index in parents else local

    node = [n for n in nodes if "skin" in n][0]
    skin = doc["skins"][node["skin"]]
    matrices = [om.MMatrix(inverse) * world(joint) for joint, inverse in
                zip(skin["joints"], gltf.read_accessor(skin["inverseBindMatrices"]))]
    points = []
    for prim in doc["meshes"][node["mesh"]]["primitives"]:
        attrs = prim["attributes"]
        for point, delta, joints, weights in zip(
                gltf.read_accessor(attrs["POSITION"]),
                gltf.read_accessor(prim["targets"][0]["POSITION"]),
                gltf.read_accessor(attrs["JOINTS_0"]),
                gltf.read_accessor(attrs["WEIGHTS_0"])):
            moved = [point[i] + weight * delta[i] for i in range(3)]
            rows = [transform_point(list(matrices[j]), moved) for j in joints]
            points.append(tuple(100.0 * sum(w * row[i] for w, row in zip(weights, rows))
                                for i in range(3)))
    return points


def assert_faces_out(gltf):
    """Every triangle of the box winds outwards and its normals say the same."""
    for mesh in gltf.doc["meshes"]:
        for prim in mesh["primitives"]:
            triangles = corners(gltf, prim)
            assert all(flat(t) for t in triangles), "normals against the winding"
            places = [p for t in triangles for p, _ in t]
            middle = [sum(p[i] for p in places) / len(places) for i in range(3)]
            for triangle in triangles:
                out = [sum(p[i] for p, _ in triangle) / 3 - middle[i] for i in range(3)]
                assert sum(o * n for o, n in zip(out, triangle[0][1])) > 0, "inside out"


def assert_shape_faces_out(shape, case):
    selection = om.MSelectionList()
    selection.add(shape)
    mfn = om.MFnMesh(selection.getDagPath(0))
    points = mfn.getPoints(om.MSpace.kWorld)
    middle = [sum(p[i] for p in points) / len(points) for i in range(3)]
    for face in range(mfn.numPolygons):
        ids = mfn.getPolygonVertices(face)
        normal = mfn.getPolygonNormal(face, om.MSpace.kWorld)
        out = [sum(points[v][i] for v in ids) / len(ids) - middle[i] for i in range(3)]
        assert sum(o * normal[i] for i, o in enumerate(out)) > 0, (case, "inside out", face)


def assert_bound_where_the_joints_are(case):
    """Each bind matrix is the inverse of its joint at the bind pose, as Maya's
    own binding leaves it, so tools that read the bind pose from it agree."""
    skin = cmds.ls(type="skinCluster")[0]
    for joint in cmds.skinCluster(skin, query=True, influence=True):
        plug = cmds.listConnections(joint + ".worldMatrix[0]", plugs=True,
                                    type="skinCluster")[0]
        bound = cmds.getAttr(plug.replace(".matrix[", ".bindPreMatrix["))
        world = om.MMatrix(cmds.getAttr(joint + ".worldMatrix[0]"))
        assert (om.MMatrix(bound) * world).isEquivalent(om.MMatrix(), 1e-4), (case, joint)


def check_skin_bind_matrix():
    """A skin bound with its mesh off the origin lands where Maya shows it."""
    poses = [(frame, weight) for frame in (1, 10) for weight in (0.0, 1.0)]
    for case in ("plain", "translated", "rotated", "scaled", "mirrored", "metres",
                 "rig", "moved_back", "holds_a_node"):
        body, root, blend = skinned_box(case)
        out = os.path.join(OUT, "bind_%s.glb" % case)
        exporter.export_nodes(cmds.ls(body, root, long=True), out, {
            "format": "glb", "exportAnimation": True,
            "clips": [{"name": "bend", "start": 1, "end": 10}]})
        gltf = read(out)

        # A mesh moved since the bind is written where it was bound: glTF has
        # nowhere to keep a move that a skinned mesh made on its own.
        if case == "moved_back":
            cmds.setAttr(body + ".translateX", 3)
            cmds.setAttr(body + ".translateY", 1)
        want = {}
        for frame, weight in poses:
            cmds.currentTime(frame)
            cmds.setAttr(blend + ".weight[0]", weight)
            want[frame, weight] = world_points(body)
            off = same_points(skinned_points(gltf, frame, weight), want[frame, weight])
            assert off < 0.01, (case, frame, weight, off)
        cmds.currentTime(1)
        assert_faces_out(gltf)
        tag = cmds.objExists("tag") and cmds.xform("tag", query=True, worldSpace=True,
                                                   translation=True)

        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        importer.import_file(out, dict(IMPORT_OPTIONS))
        shape = [s for s in mesh_shapes() if cmds.listConnections(s, type="skinCluster")][0]
        blend = cmds.ls(type="blendShape")[0]
        for frame, weight in poses:
            cmds.currentTime(frame)
            cmds.setAttr(blend + ".weight[0]", weight)
            off = same_points(world_points(shape), want[frame, weight])
            assert off < 0.01, (case, "imported", frame, weight, off)
        cmds.currentTime(1)
        cmds.setAttr(blend + ".weight[0]", 0)
        assert_shape_faces_out(shape, case)
        if case != "holds_a_node":
            assert_bound_where_the_joints_are(case)
        if tag:
            got = cmds.xform("tag", query=True, worldSpace=True, translation=True)
            assert math.dist(got, tag) < 0.01, (case, "child of the mesh", got, tag)

    # In a scene in metres the bind matrices are still Maya's centimetres: at
    # the bind pose the skin must not move the mesh it was given.
    cmds.file(new=True, force=True)
    cmds.currentUnit(linear="m")
    importer.import_file(os.path.join(OUT, "bind_plain.glb"), dict(IMPORT_OPTIONS))
    cmds.currentTime(1)
    shape = [s for s in mesh_shapes() if cmds.listConnections(s, type="skinCluster")][0]
    skin = cmds.ls(type="skinCluster")[0]
    deformed = world_points(shape)
    cmds.setAttr(skin + ".envelope", 0)
    off = same_points(deformed, world_points(shape))
    assert off < 0.01, ("metre scene", off)
    cmds.currentUnit(linear="cm")

    # The same vertex code bakes unskinned meshes under applyTransforms.
    cmds.file(new=True, force=True)
    box = cmds.polyCube(name="box", constructionHistory=False)[0]
    wide = cmds.duplicate(box, name="wide")[0]
    cmds.move(1, 0, 0, wide + ".vtx[0]", relative=True)
    blend = cmds.blendShape(wide, box)[0]
    cmds.delete(wide)
    cmds.rotate(0, 90, 0, box)
    cmds.scale(-1, 1, 1, box)
    out = os.path.join(OUT, "baked.glb")
    exporter.export_nodes(cmds.ls(box, long=True), out, {
        "format": "glb", "exportAnimation": False, "applyTransforms": True})
    gltf = read(out)
    assert_faces_out(gltf)
    prim = gltf.doc["meshes"][0]["primitives"][0]
    moved = [tuple(100.0 * (p[i] + d[i]) for i in range(3)) for p, d in zip(
        gltf.read_accessor(prim["attributes"]["POSITION"]),
        gltf.read_accessor(prim["targets"][0]["POSITION"]))]
    cmds.setAttr(blend + ".weight[0]", 1)
    off = same_points(moved, world_points(box))
    assert off < 0.01, off
    cmds.currentUnit(linear="cm")
    print("skin bind matrix ok")


def check_import_units():
    """A file comes in at one real size whatever unit the scene is in: mesh,
    morph, skin, animation, cameras, and the options that move the import."""
    body, root, _ = skinned_box("translated")
    crate = cmds.polyCube(name="crate", constructionHistory=False)[0]
    cmds.move(-6, 2, 1, crate)
    skinned = os.path.join(OUT, "units.glb")
    exporter.export_nodes(cmds.ls(body, root, crate, long=True), skinned, {
        "format": "glb", "exportAnimation": True,
        "clips": [{"name": "bend", "start": 1, "end": 10}]})
    plain = os.path.join(OUT, "units_plain.glb")
    exporter.export_nodes(cmds.ls(crate, long=True), plain, {
        "format": "glb", "exportAnimation": False})
    camera = write("units_camera.gltf", {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "eye", "camera": 0, "translation": [0, 0.05, 0.2]}],
        "cameras": [{"type": "orthographic", "orthographic": {
            "xmag": 0.5, "ymag": 0.5, "znear": 0.02, "zfar": 7}}]})

    def measured(path, unit, options):
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear=unit)
        importer.import_file(path, dict(IMPORT_OPTIONS, **options))
        cmds.currentUnit(linear="cm")
        found = {}
        for frame in (1, 10):
            cmds.currentTime(frame)
            for weight in (0.0, 1.0):
                for blend in cmds.ls(type="blendShape"):
                    cmds.setAttr(blend + ".weight[0]", weight)
                for shape in mesh_shapes():
                    name = cmds.listRelatives(shape, parent=True)[0]
                    found[name, frame, weight] = world_points(shape)
        for shape in cmds.ls(type="camera"):
            if not cmds.camera(shape, query=True, startupCamera=True):
                found["camera"] = [
                    (cmds.getAttr(shape + ".nearClipPlane"), cmds.getAttr(shape + ".farClipPlane"),
                     cmds.getAttr(shape + ".orthographicWidth")),
                    cmds.xform(cmds.listRelatives(shape, parent=True)[0], query=True,
                               worldSpace=True, translation=True)]
        return found

    for path, options in ((skinned, {}), (skinned, {"dropToFloor": True}),
                          (plain, {"bakeTransforms": True, "flatten": True}),
                          (plain, {"centerOnOrigin": True}), (camera, {})):
        want = measured(path, "cm", options)
        assert want, path
        for unit in ("m", "mm", "in"):
            got = measured(path, unit, options)
            assert set(got) == set(want), (unit, options)
            for key in want:
                off = same_points(got[key], want[key])
                assert off < 0.001, (unit, options, key, off)
    print("import units ok")


def mesh_shapes():
    return cmds.ls(type="mesh", long=True, noIntermediate=True)


def faces_by_material(shape):
    found = {}
    for group in set(cmds.listConnections(shape, type="shadingEngine") or []):
        members = cmds.ls(cmds.sets(group, query=True), flatten=True)
        found[group] = sorted(int(m.split("[")[-1][:-1]) for m in members if ".f[" in m)
    return found


def check_one_shape():
    """The primitives of a mesh make one shape with a material per face."""
    cmds.file(new=True, force=True)
    buffer = Buffer()
    prims = []
    for side in range(2):
        prim = triangle(buffer)
        prim["material"] = side
        prims.append(prim)
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "two", "mesh": 0}],
        "meshes": [{"primitives": prims}],
        "materials": [{"name": "red", "pbrMetallicRoughness": {}},
                      {"name": "blue", "pbrMetallicRoughness": {}}],
    })
    importer.import_file(write("one_shape.gltf", doc), dict(IMPORT_OPTIONS))
    shapes = mesh_shapes()
    assert len(shapes) == 1, shapes
    assert cmds.polyEvaluate(shapes[0], face=True) == 2
    assert sorted(faces_by_material(shapes[0]).values()) == [[0], [1]], \
        faces_by_material(shapes[0])
    print("one shape ok")


def border_edges(shape):
    return [e for e in range(cmds.polyEvaluate(shape, edge=True))
            if len(cmds.polyInfo("%s.e[%d]" % (shape, e), edgeToFace=True)[0].split()) == 3]


def flat_cube(buffer):
    """A cube as exporters write it: four vertices per side, each with the
    side's normal and its own square of UVs."""
    points, normals, uvs, indices = [], [], [], []
    for axis in range(3):
        for sign in (1, -1):
            normal = [0, 0, 0]
            normal[axis] = sign
            u = [0, 0, 0]
            u[(axis + 1) % 3] = sign
            v = [0, 0, 0]
            v[(axis + 2) % 3] = 1
            first = len(points)
            for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                points.append(tuple(normal[i] + a * u[i] + b * v[i] for i in range(3)))
                normals.append(tuple(normal))
                uvs.append((first // 4 * 2 + (a + 1) / 2.0, (b + 1) / 2.0))
            indices += [first, first + 1, first + 2, first, first + 2, first + 3]
    return {
        "attributes": {
            "POSITION": buffer.add(points, "VEC3", minmax=True),
            "NORMAL": buffer.add(normals, "VEC3"),
            "TEXCOORD_0": buffer.add(uvs, "VEC2"),
        },
        "indices": buffer.add(indices, "SCALAR", UINT),
    }


def import_one(name, prim, options=IMPORT_OPTIONS):
    cmds.file(new=True, force=True)
    buffer = Buffer()
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": name, "mesh": 0}],
        "meshes": [{"primitives": [prim(buffer)]}],
    })
    importer.import_file(write(name + ".gltf", doc), dict(options))
    shapes = mesh_shapes()
    assert len(shapes) == 1, shapes
    return shapes[0]


def mesh_fn(shape):
    selection = om.MSelectionList()
    selection.add(shape)
    return om.MFnMesh(selection.getDagPath(0))


def hard_edges(shape):
    """Hard edges between two faces: Maya counts every border edge hard."""
    mesh = mesh_fn(shape)
    borders = set(border_edges(shape))
    return sum(not mesh.isEdgeSmooth(edge) for edge in range(mesh.numEdges)
               if edge not in borders)


def locked_normals(shape):
    mesh = mesh_fn(shape)
    return sum(mesh.isNormalLocked(normal) for normal in range(mesh.numNormals))


def assert_normals(shape, want):
    """Every face corner has the normal want(point, face normal) gives."""
    mesh = mesh_fn(shape)
    points = mesh.getPoints()
    for face in range(mesh.numPolygons):
        face_normal = mesh.getPolygonNormal(face)
        for vertex in mesh.getPolygonVertices(face):
            got = mesh.getFaceVertexNormal(face, vertex)
            expected = om.MVector(want(points[vertex], face_normal)).normal()
            assert got * expected > 0.9998, (shape, face, vertex, got, expected)


def check_cube():
    shape = import_one("cube", flat_cube)
    assert cmds.polyEvaluate(shape, vertex=True) == 8, cmds.polyEvaluate(shape, vertex=True)
    assert not border_edges(shape), border_edges(shape)
    assert cmds.polyEvaluate(shape, uvShell=True) == 6
    assert hard_edges(shape) == 12 and not locked_normals(shape), \
        (hard_edges(shape), locked_normals(shape))
    assert_normals(shape, lambda point, face_normal: face_normal)
    # The default options also freeze the transforms.
    shape = import_one("cube_default", flat_cube, {"skipMaterials": True})
    assert hard_edges(shape) == 12 and not locked_normals(shape), \
        (hard_edges(shape), locked_normals(shape))

    # No NORMAL in the file means flat shading: every edge is hard.
    def bare_cube(buffer):
        prim = flat_cube(buffer)
        del prim["attributes"]["NORMAL"]
        return prim

    shape = import_one("cube_bare", bare_cube)
    assert hard_edges(shape) == 18 and not locked_normals(shape), \
        (hard_edges(shape), locked_normals(shape))
    assert_normals(shape, lambda point, face_normal: face_normal)
    print("cube ok")


def smooth_sphere(buffer, rows=8, columns=12):
    """A UV sphere as exporters write it: seam and pole vertices repeated with
    their own UVs, each normal the angle weighted average of its faces."""
    points, uvs = [], []
    for row in range(rows + 1):
        phi = math.pi * row / rows
        for column in range(columns + 1):
            theta = 2 * math.pi * (column % columns) / columns
            points.append(tuple(round(c, 6) for c in (
                math.sin(phi) * math.cos(theta), math.cos(phi), math.sin(phi) * math.sin(theta))))
            uvs.append((column / float(columns), row / float(rows)))
    indices = []
    for row in range(rows):
        for column in range(columns):
            a = row * (columns + 1) + column
            b = a + columns + 1
            indices += [a, a + 1, b, a + 1, b + 1, b]
    sums = {}
    for start in range(0, len(indices), 3):
        corners = [om.MVector(points[i]) for i in indices[start:start + 3]]
        face = (corners[1] - corners[0]) ^ (corners[2] - corners[0])
        if face.length() < 1e-9:
            continue
        for k in range(3):
            angle = (corners[(k + 1) % 3] - corners[k]).angle(corners[(k + 2) % 3] - corners[k])
            key = points[indices[start + k]]
            sums[key] = sums.get(key, om.MVector()) + face.normal() * angle
    normals = [tuple(sums[point].normal()) for point in points]
    return {
        "attributes": {
            "POSITION": buffer.add(points, "VEC3", minmax=True),
            "NORMAL": buffer.add(normals, "VEC3"),
            "TEXCOORD_0": buffer.add(uvs, "VEC2"),
        },
        "indices": buffer.add(indices, "SCALAR", UINT),
    }, {point: sums[point].normal() for point in points}


def check_sphere():
    by_point = {}

    def sphere(buffer):
        prim, normals = smooth_sphere(buffer)
        by_point.update(normals)
        return prim

    shape = import_one("sphere", sphere)
    assert cmds.polyEvaluate(shape, vertex=True) == 7 * 12 + 2
    assert not border_edges(shape) and not hard_edges(shape) and not locked_normals(shape), \
        (border_edges(shape), hard_edges(shape), locked_normals(shape))
    assert cmds.polyEvaluate(shape, uvShell=True) == 1
    assert_normals(shape, lambda point, face_normal: by_point[
        tuple(round(c / 100.0, 6) for c in (point.x, point.y, point.z))])
    print("sphere ok")


def check_two_sided():
    """A card and its back at the same place, with opposite leaning normals:
    each side keeps its own."""
    front = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    lean = [(0.3, 0.2, 1), (-0.3, 0.2, 1), (0.1, -0.4, 1), (0.2, 0.1, 1)]

    def card(buffer):
        return {
            "attributes": {
                "POSITION": buffer.add(front + front, "VEC3", minmax=True),
                "NORMAL": buffer.add(lean + [(-x, -y, -z) for x, y, z in lean], "VEC3"),
            },
            "indices": buffer.add([0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6], "SCALAR", UINT),
        }

    def want(point, face_normal):
        corner = front.index((round(point.x / 100.0), round(point.y / 100.0), 0))
        side = 1 if face_normal.z > 0 else -1
        return tuple(side * c for c in lean[corner])

    shape = import_one("card", card)
    assert cmds.polyEvaluate(shape, vertex=True) == 4
    assert_normals(shape, want)
    print("two sided ok")


def custom_normals(buffer):
    """A plane whose normals all lean one way, as baked into foliage cards."""
    points = [(x, 0, z) for z in (0, 1, 2) for x in (0, 1, 2)]
    indices = []
    for z in range(2):
        for x in range(2):
            a = z * 3 + x
            indices += [a, a + 3, a + 1, a + 1, a + 3, a + 4]
    return {
        "attributes": {
            "POSITION": buffer.add(points, "VEC3", minmax=True),
            "NORMAL": buffer.add([(0.6, 0.8, 0)] * 9, "VEC3"),
        },
        "indices": buffer.add(indices, "SCALAR", UINT),
    }


def check_custom_normals():
    shape = import_one("leaning", custom_normals)
    assert locked_normals(shape) and not hard_edges(shape), \
        (locked_normals(shape), hard_edges(shape))
    assert_normals(shape, lambda point, face_normal: (0.6, 0.8, 0))
    print("custom normals ok")


FOLD_POINTS = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),
               (0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]


def fold(buffer):
    """Two sides at a right angle with their own vertices and normals, the
    UVs running on across the fold."""
    points = FOLD_POINTS
    normals = [(0, 0, 1)] * 4 + [(0, -1, 0)] * 4
    uvs = [(0, 0), (1, 0), (1, 1), (0, 1), (0, 1), (1, 1), (1, 2), (0, 2)]
    return {
        "attributes": {
            "POSITION": buffer.add(points, "VEC3", minmax=True),
            "NORMAL": buffer.add(normals, "VEC3"),
            "TEXCOORD_0": buffer.add(uvs, "VEC2"),
        },
        "indices": buffer.add([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7], "SCALAR", UINT),
    }


def check_fold():
    shape = import_one("fold", fold)
    assert cmds.polyEvaluate(shape, vertex=True) == 6
    assert len(border_edges(shape)) == 6, border_edges(shape)
    assert cmds.polyEvaluate(shape, uvShell=True) == 1
    assert hard_edges(shape) == 1 and not locked_normals(shape), \
        (hard_edges(shape), locked_normals(shape))
    print("fold ok")


def check_import_colors():
    """COLOR_0 lands in the current colour set, each corner with its colour,
    here from a normalized RGB accessor. Colours that differ at the fold do
    not keep its vertices apart."""
    def color(side, point):
        return (point[0] * 0.5 + side * 0.25, point[1] * 0.5, point[2] * 0.5 + 0.25)

    def colored_fold(buffer):
        prim = fold(buffer)
        rows = [tuple(int(round(c * 65535)) for c in color(i // 4, point))
                for i, point in enumerate(FOLD_POINTS)]
        prim["attributes"]["COLOR_0"] = buffer.add(rows, "VEC3", USHORT)
        buffer.accessors[-1]["normalized"] = True
        return prim

    shape = import_one("colored", colored_fold)
    assert cmds.polyEvaluate(shape, vertex=True) == 6
    assert cmds.polyColorSet(shape, query=True, currentColorSet=True) == ["colorSet1"]
    mesh = mesh_fn(shape)
    points = mesh.getPoints()
    got = mesh.getFaceVertexColors()
    corner = 0
    for face in range(mesh.numPolygons):
        side = 0 if mesh.getPolygonNormal(face).z > 0.5 else 1
        for vertex in mesh.getPolygonVertices(face):
            point = points[vertex] / 100.0
            want = color(side, (point.x, point.y, point.z)) + (1.0,)
            assert all(close(a, b) for a, b in zip(got[corner], want)), \
                (face, vertex, got[corner], want)
            corner += 1

    # The namespace clean-up the import defers, then the import in one step.
    cmds.undo()
    assert cmds.undoInfo(query=True, undoName=True) == "glb_io import"
    cmds.undo()
    assert not mesh_shapes(), mesh_shapes()
    print("colors ok")


def check_merge():
    """Vertices at one place merge unless their skin weights or morph deltas
    differ; the merged mesh still skins, morphs, and undoes as one step."""
    cmds.file(new=True, force=True)
    cmds.undoInfo(state=True)
    buffer = Buffer()
    # Two primitives meet on the row y=1. There the vertex at x=0 agrees in
    # both, x=1 has other weights and x=2 another morph delta.
    rows = {0: [], 1: []}
    for part, (low, high) in enumerate(((0, 1), (1, 2))):
        for y in (low, high):
            for x in (0, 1, 2):
                spine = y / 2.0
                if (x, y) == (1, 1):
                    spine = 0.5 + 0.1 * part
                lift = 0.5 * part if (x, y) == (2, 1) else 0.0
                rows[part].append(((x, y, 0), spine, (0, 0, lift)))
    prims = []
    for part in (0, 1):
        points = [row[0] for row in rows[part]]
        prims.append({
            "attributes": {
                "POSITION": buffer.add(points, "VEC3", minmax=True),
                "JOINTS_0": buffer.add([(0, 1, 0, 0)] * 6, "VEC4", USHORT),
                "WEIGHTS_0": buffer.add([(1 - r[1], r[1], 0, 0) for r in rows[part]], "VEC4"),
            },
            "indices": buffer.add([0, 1, 4, 0, 4, 3, 1, 2, 5, 1, 5, 4], "SCALAR", UINT),
            "targets": [{"POSITION": buffer.add([r[2] for r in rows[part]], "VEC3",
                                                minmax=True)}],
        })
    identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    up = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, -1, 0, 1)
    doc = buffer.finish({
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "strip", "mesh": 0, "skin": 0},
            {"name": "hip", "children": [2]},
            {"name": "spine", "translation": [0, 1, 0]},
        ],
        "meshes": [{"primitives": prims, "weights": [0]}],
        "skins": [{"joints": [1, 2], "inverseBindMatrices": buffer.add([identity, up], "MAT4")}],
    })
    before = set(cmds.ls())
    importer.import_file(write("merge.gltf", doc), dict(IMPORT_OPTIONS))
    shapes = mesh_shapes()
    assert len(shapes) == 1, shapes
    shape = shapes[0]
    assert cmds.polyEvaluate(shape, vertex=True) == 11, cmds.polyEvaluate(shape, vertex=True)
    assert cmds.polyEvaluate(shape, face=True) == 8

    # Move the spine joint 1 m along z and turn the morph on: each vertex
    # lands where its own weight and delta put it.
    cmds.setAttr(cmds.ls("spine", type="joint")[0] + ".translateZ", 100.0)
    cmds.setAttr(cmds.ls(type="blendShape")[0] + ".weight[0]", 1.0)
    want = sorted(set(
        (x * 100.0, y * 100.0, round(100.0 * (spine + lift[2]), 3))
        for part in (0, 1) for (x, y, _z), spine, lift in rows[part]))
    got = sorted(
        tuple(round(c, 3) for c in cmds.pointPosition("%s.vtx[%d]" % (shape, v), world=True))
        for v in range(11))
    assert got == want, (got, want)

    # The morph weight, the joint, the namespace clean-up the import defers,
    # then the import as one step.
    for _ in range(3):
        cmds.undo()
    assert cmds.undoInfo(query=True, undoName=True) == "glb_io import"
    cmds.undo()
    assert set(cmds.ls()) == before, set(cmds.ls()) ^ before
    print("merge ok")


def main():
    check_one_shape()
    check_cube()
    check_two_sided()
    check_fold()
    check_sphere()
    check_custom_normals()
    check_import_colors()
    check_merge()
    check_names()
    check_target_names()
    check_cubic()
    check_cubic_weights()
    check_skin_names()
    check_draco()
    check_reduce_keys()
    check_missing_texture()
    check_uv_sets()
    check_face_materials()
    check_colors()
    check_material_colours()
    check_normals()
    check_shapes()
    check_instances()
    check_weld()
    check_skin_bind_matrix()
    check_import_units()
    print("SUCCESS")


if __name__ == "__main__":
    main()
