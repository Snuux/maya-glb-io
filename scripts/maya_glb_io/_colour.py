"""Material colours between the scene's rendering space and glTF.

glTF holds `baseColorFactor` and `emissiveFactor` as linear values with Rec.709
primaries. A Maya material holds its colour in the rendering space, ACEScg in a
new scene. Texture colour spaces are the file nodes' business and are not
touched here.
"""
from __future__ import annotations

from maya import cmds
import maya.api.OpenMaya as om

REC709 = "scene-linear Rec.709-sRGB"

# Rows of the matrix that takes a linear colour from the space to Rec.709, and
# of its inverse.
_TO_REC709 = {
    "ACEScg": (
        (1.7050509927, -0.6217921207, -0.0832588720),
        (-0.1302564176, 1.1408047365, -0.0105483191),
        (-0.0240033568, -0.1289689760, 1.1529723328),
    ),
}
_FROM_REC709 = {
    "ACEScg": (
        (0.6130974024, 0.3395231462, 0.0473794514),
        (0.0701937225, 0.9163538791, 0.0134523985),
        (0.0206155929, 0.1095697729, 0.8698146342),
    ),
}
_warned = set()


def _matrix(table, direction):
    if not cmds.colorManagementPrefs(query=True, cmEnabled=True):
        return None
    space = cmds.colorManagementPrefs(query=True, renderingSpaceName=True)
    if space == REC709:
        return None
    if space not in table and space not in _warned:
        _warned.add(space)
        om.MGlobal.displayWarning(
            "[glb_io] no colour matrix for the rendering space '%s'; material "
            "colours are %s as stored" % (space, direction)
        )
    return table.get(space)


def _apply(matrix, rgb):
    return [sum(row[i] * rgb[i] for i in range(3)) for row in matrix]


def to_gltf(rgb):
    """Rendering space to linear Rec.709, clamped to what glTF allows."""
    matrix = _matrix(_TO_REC709, "written")
    if matrix is None:
        return list(rgb[:3])
    return [round(min(max(v, 0.0), 1.0), 6) for v in _apply(matrix, rgb)]


def from_gltf(rgb):
    """Linear Rec.709 to the rendering space."""
    matrix = _matrix(_FROM_REC709, "set")
    if matrix is None:
        return list(rgb[:3])
    return _apply(matrix, rgb)


def material_from_gltf(mat):
    """A copy of a glTF material with both colour factors in the rendering space."""
    mat = dict(mat)
    if "emissiveFactor" in mat:
        mat["emissiveFactor"] = from_gltf(mat["emissiveFactor"])
    pbr = mat.get("pbrMetallicRoughness")
    if pbr and "baseColorFactor" in pbr:
        factor = pbr["baseColorFactor"]
        pbr = dict(pbr, baseColorFactor=from_gltf(factor) + list(factor[3:]))
        mat["pbrMetallicRoughness"] = pbr
    return mat
