"""Load and draw the STEP-derived GLB model in the simulator's OpenGL viewport."""
import ctypes
import json
import math
import struct
from collections import defaultdict
from pathlib import Path

import numpy as np
import pygame
from OpenGL import GL
from OpenGL.GLU import gluPerspective

from common.hal import MOTOR_ID_BY_ROLE


_UPPER_HANDLE_NODES = {
    "Quarter Handle Assem UR",
    "Quarter Handle Assem UL",
    "Handle Bar with Grip:1",
}
_LOWER_HANDLE_NODES = {
    "Quarter Handle Assem LR",
    "Quarter Handle Assem LL",
    "Handle Bar with Grip(Mirror):1",
}
# These X-axis hinge centers coincide with the upper/lower bearing lines.
_UPPER_HANDLE_PIVOT = (0.0, 106.0, 75.4)
_LOWER_HANDLE_PIVOT = (0.0, -106.0, 75.4)
_CENTRAL_ROTATION_NODES = {
    "Eye",
    "Inner Face Structural Plate",
    "Eyelids",
    "Gimbal Assembly",
}
_EYE_SURROUND_PANEL_NODE = "=>[0:1:1:67]"


_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
_DTYPES = {
    5121: np.dtype("u1"),
    5123: np.dtype("<u2"),
    5125: np.dtype("<u4"),
    5126: np.dtype("<f4"),
}


def _local_matrix(node):
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=np.float64).reshape((4, 4), order="F")

    x, y, z, w = node.get("rotation", (0.0, 0.0, 0.0, 1.0))
    rotation = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0],
        [0, 0, 0, 1],
    ], dtype=np.float64)
    translation = np.eye(4, dtype=np.float64)
    translation[:3, 3] = node.get("translation", (0.0, 0.0, 0.0))
    scale = np.diag((*node.get("scale", (1.0, 1.0, 1.0)), 1.0))
    return translation @ rotation @ scale


class CadModel:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(f"3D model asset not found: {self.path}")

        data = self.path.read_bytes()
        if len(data) < 20 or data[:4] != b"glTF":
            raise ValueError(f"Not a binary glTF model: {self.path}")
        version, total_length = struct.unpack_from("<II", data, 4)
        if version != 2 or total_length != len(data):
            raise ValueError(f"Unsupported or incomplete glTF model: {self.path}")

        offset, document, binary = 12, None, None
        while offset < len(data):
            length, chunk_type = struct.unpack_from("<I4s", data, offset)
            offset += 8
            chunk = data[offset:offset + length]
            offset += length
            if chunk_type == b"JSON":
                document = json.loads(chunk.decode("utf-8").rstrip(" \t\r\n\0"))
            elif chunk_type == b"BIN\0":
                binary = chunk
        if document is None or binary is None:
            raise ValueError(f"Missing glTF data chunks: {self.path}")

        self.gltf, self.binary = document, binary
        self.nodes = document["nodes"]
        eye_node = next(
            (node for node in self.nodes if node.get("name") == "Eye"), None)
        if eye_node is None:
            raise ValueError(f"3D model has no Eye node: {self.path}")
        self.eye_pivot = tuple(
            float(value) for value in _local_matrix(eye_node)[:3, 3])
        self.mesh_batches, self.mesh_bounds = self._load_meshes()
        self.roots = document["scenes"][document.get("scene", 0)]["nodes"]
        self.center, self.radius = self._model_bounds()
        self.yaw, self.pitch = 0.0, 85.0
        self.distance = self.radius / math.tan(math.radians(22.5)) * 1.35
        self._ui_texture = None

    def _read_accessor(self, accessor_index):
        accessor = self.gltf["accessors"][accessor_index]
        if "sparse" in accessor:
            raise ValueError("Sparse glTF accessors are not supported")
        view = self.gltf["bufferViews"][accessor["bufferView"]]
        dtype = _DTYPES[accessor["componentType"]]
        components = _COMPONENTS[accessor["type"]]
        count = accessor["count"]
        stride = view.get("byteStride", dtype.itemsize * components)
        offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        if components == 1:
            values = np.ndarray(
                (count,), dtype=dtype, buffer=self.binary, offset=offset,
                strides=(stride,))
        else:
            values = np.ndarray(
                (count, components), dtype=dtype, buffer=self.binary, offset=offset,
                strides=(stride, dtype.itemsize))
        return values.copy()

    def _load_meshes(self):
        materials = self.gltf.get("materials", [])
        batches, bounds = [], []
        for mesh in self.gltf["meshes"]:
            grouped = defaultdict(lambda: ([], [], []))
            mesh_min, mesh_max = None, None
            for primitive in mesh["primitives"]:
                if primitive.get("mode", 4) != 4:
                    continue
                positions = self._read_accessor(primitive["attributes"]["POSITION"])
                normals = self._read_accessor(primitive["attributes"]["NORMAL"])
                indices = self._read_accessor(primitive["indices"]).astype(np.uint32)
                material_index = primitive.get("material", -1)
                vertices, vertex_normals, triangle_indices = grouped[material_index]
                triangle_indices.extend((indices + sum(len(v) for v in vertices)).tolist())
                vertices.append(positions)
                vertex_normals.append(normals)
                lo, hi = positions.min(axis=0), positions.max(axis=0)
                mesh_min = lo if mesh_min is None else np.minimum(mesh_min, lo)
                mesh_max = hi if mesh_max is None else np.maximum(mesh_max, hi)

            mesh_batches = []
            for material_index, (vertices, normals, indices) in grouped.items():
                packed = np.concatenate(
                    (np.concatenate(vertices), np.concatenate(normals)), axis=1
                ).astype(np.float32, copy=False)
                index_array = np.asarray(indices, dtype=np.uint32)
                vbo = GL.glGenBuffers(1)
                GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
                GL.glBufferData(
                    GL.GL_ARRAY_BUFFER, packed.nbytes, packed, GL.GL_STATIC_DRAW)
                if material_index >= 0:
                    color = materials[material_index].get(
                        "pbrMetallicRoughness", {}).get(
                            "baseColorFactor", (0.75, 0.78, 0.82, 1.0))
                else:
                    color = (0.75, 0.78, 0.82, 1.0)
                if len(index_array) % 3:
                    raise ValueError(f"Mesh {len(batches)} has a non-triangle index count")
                ibo = GL.glGenBuffers(1)
                GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ibo)
                GL.glBufferData(
                    GL.GL_ELEMENT_ARRAY_BUFFER, index_array.nbytes,
                    index_array, GL.GL_STATIC_DRAW)
                mesh_batches.append((vbo, ibo, len(index_array), tuple(color)))
            batches.append(mesh_batches)
            bounds.append((mesh_min, mesh_max))
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, 0)
        GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, 0)
        return batches, bounds

    def _model_bounds(self):
        all_min, all_max = None, None

        def visit(node_index, parent_matrix):
            nonlocal all_min, all_max
            node = self.nodes[node_index]
            matrix = parent_matrix @ _local_matrix(node)
            mesh_index = node.get("mesh")
            if mesh_index is not None:
                lo, hi = self.mesh_bounds[mesh_index]
                corners = np.array([
                    (x, y, z, 1.0)
                    for x in (lo[0], hi[0])
                    for y in (lo[1], hi[1])
                    for z in (lo[2], hi[2])
                ])
                points = (matrix @ corners.T).T[:, :3]
                part_min, part_max = points.min(axis=0), points.max(axis=0)
                all_min = part_min if all_min is None else np.minimum(all_min, part_min)
                all_max = part_max if all_max is None else np.maximum(all_max, part_max)
            for child in node.get("children", []):
                visit(child, matrix)

        for root in self.roots:
            visit(root, np.eye(4))
        center = (all_min + all_max) * 0.5
        radius = float(np.linalg.norm(all_max - all_min) * 0.5)
        return center, radius

    def orbit(self, dx, dy):
        self.yaw = (self.yaw + dx * 0.5) % 360
        self.pitch = max(-85.0, min(85.0, self.pitch + dy * 0.5))

    def zoom(self, steps):
        self.distance = max(
            self.radius * 1.15,
            min(self.radius * 8.0, self.distance * (0.88 ** steps)))

    def _motor_pose(self, motors):
        upper_lid = motors[MOTOR_ID_BY_ROLE["upper_eyelid"]]
        lower_lid = motors[MOTOR_ID_BY_ROLE["lower_eyelid"]]
        upper_handle = motors[MOTOR_ID_BY_ROLE["upper_handle"]]
        lower_handle = motors[MOTOR_ID_BY_ROLE["lower_handle"]]
        requested_pupil_x = (motors[MOTOR_ID_BY_ROLE["pupil_x"]] - 0.5) * 24.0
        requested_pupil_y = (motors[MOTOR_ID_BY_ROLE["pupil_y"]] - 0.5) * 24.0
        requested_panel_x = (motors[MOTOR_ID_BY_ROLE["panel_x"]] - 0.5) * 24.0
        requested_panel_y = (motors[MOTOR_ID_BY_ROLE["panel_y"]] - 0.5) * 24.0
        requested_rotation = (
            motors[MOTOR_ID_BY_ROLE["central_axis_rotation"]] - 0.5) * 24.0
        swept = (
            max(
                math.hypot(requested_pupil_x, requested_pupil_y),
                math.hypot(requested_panel_x, requested_panel_y))
            + 72.0 * abs(math.sin(math.radians(requested_rotation))))
        clearance = 7.0 + 13.0 * min(upper_lid, lower_lid)
        safe_fraction = min(1.0, clearance / swept) if swept else 1.0
        return {
            "pupil_x": requested_pupil_x * safe_fraction,
            "pupil_y": requested_pupil_y * safe_fraction,
            "panel_x": requested_panel_x * safe_fraction,
            "panel_y": requested_panel_y * safe_fraction,
            "central_rotation": requested_rotation * safe_fraction,
            "pupil_radius": 6.0 + 28.0 * motors[MOTOR_ID_BY_ROLE["iris_size"]],
            "upper_handle_angle": (0.5 - upper_handle) * 36.0,
            "lower_handle_angle": (lower_handle - 0.5) * 36.0,
            "upper_lid_open": upper_lid * 32.0,
            "lower_lid_open": lower_lid * 16.0,
        }

    def _draw_batch(self, batch, color_override=None):
        vbo, ibo, index_count, color = batch
        if color_override is None:
            GL.glColor4f(*color)
        else:
            GL.glColor4f(*(tuple(color_override) + (color[3],)))
        GL.glBindBuffer(GL.GL_ARRAY_BUFFER, vbo)
        GL.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, ibo)
        GL.glVertexPointer(3, GL.GL_FLOAT, 24, ctypes.c_void_p(0))
        GL.glNormalPointer(GL.GL_FLOAT, 24, ctypes.c_void_p(12))
        GL.glDrawElements(
            GL.GL_TRIANGLES, index_count, GL.GL_UNSIGNED_INT,
            ctypes.c_void_p(0))

    def _draw_mesh(self, mesh_index, color_override=None):
        for batch in self.mesh_batches[mesh_index]:
            self._draw_batch(batch, color_override)

    @staticmethod
    def _draw_pupil(radius):
        GL.glColor4f(0.008, 0.009, 0.012, 1.0)
        GL.glBegin(GL.GL_TRIANGLE_FAN)
        GL.glNormal3f(0.0, 1.0, 0.0)
        GL.glVertex3f(0.0, 0.25, 0.0)
        for step in range(49):
            angle = math.tau * step / 48
            GL.glVertex3f(
                radius * math.cos(angle), 0.25,
                radius * math.sin(angle))
        GL.glEnd()

    @staticmethod
    def _draw_lower_eyelid(opening):
        GL.glPushMatrix()
        GL.glTranslatef(0.0, -opening, 21.2)
        GL.glColor4f(0.78, 0.8, 0.84, 1.0)
        GL.glBegin(GL.GL_TRIANGLE_STRIP)
        for step in range(49):
            angle = math.pi + math.pi * step / 48
            x, y = math.cos(angle), math.sin(angle)
            GL.glNormal3f(0.0, 0.0, 1.0)
            GL.glVertex3f(65.0 * x, 65.0 * y, 0.0)
            GL.glVertex3f(57.0 * x, 57.0 * y, 0.0)
        GL.glEnd()
        GL.glPopMatrix()

    def _draw_node(self, node_index, pose, iris_color, in_iris=False):
        node = self.nodes[node_index]
        name = node.get("name", "")
        in_iris = in_iris or name == "Iris Assembly v6"
        GL.glPushMatrix()
        if name in _CENTRAL_ROTATION_NODES:
            GL.glTranslatef(*self.eye_pivot)
            GL.glRotatef(pose["central_rotation"], 0.0, 1.0, 0.0)
            GL.glTranslatef(
                -self.eye_pivot[0], -self.eye_pivot[1], -self.eye_pivot[2])
        if name == _EYE_SURROUND_PANEL_NODE:
            GL.glTranslatef(pose["panel_x"], pose["panel_y"], 0.0)
        elif name in _UPPER_HANDLE_NODES:
            pivot = _UPPER_HANDLE_PIVOT
            angle = pose["upper_handle_angle"]
            GL.glTranslatef(*pivot)
            GL.glRotatef(angle, 1.0, 0.0, 0.0)
            GL.glTranslatef(-pivot[0], -pivot[1], -pivot[2])
        elif name in _LOWER_HANDLE_NODES:
            pivot = _LOWER_HANDLE_PIVOT
            angle = pose["lower_handle_angle"]
            GL.glTranslatef(*pivot)
            GL.glRotatef(angle, 1.0, 0.0, 0.0)
            GL.glTranslatef(-pivot[0], -pivot[1], -pivot[2])
        GL.glMultMatrixf(np.ascontiguousarray(_local_matrix(node).T, dtype=np.float32))

        if name == "Eye":
            GL.glTranslatef(pose["pupil_x"], pose["pupil_y"], 0.0)
        elif name == "Fused Lid:1":
            GL.glTranslatef(0.0, -pose["upper_lid_open"], 0.0)

        mesh_index = node.get("mesh")
        if mesh_index is not None:
            color_override = iris_color if in_iris else None
            self._draw_mesh(mesh_index, color_override)
            if name == "Blade:1":
                self._draw_pupil(pose["pupil_radius"])
        for child in node.get("children", []):
            self._draw_node(child, pose, iris_color, in_iris)
        if name == "Eye":
            self._draw_lower_eyelid(pose["lower_lid_open"])
        GL.glPopMatrix()

    def _draw_overlay(self, surface):
        GL.glViewport(0, 0, surface.get_width(), surface.get_height())
        if self._ui_texture is None:
            self._ui_texture = GL.glGenTextures(1)
            GL.glBindTexture(GL.GL_TEXTURE_2D, self._ui_texture)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
            GL.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
            GL.glTexParameteri(
                GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
            GL.glTexParameteri(
                GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        GL.glBindTexture(GL.GL_TEXTURE_2D, self._ui_texture)
        pixels = pygame.image.tostring(surface, "RGBA", True)
        GL.glTexImage2D(
            GL.GL_TEXTURE_2D, 0, GL.GL_RGBA, surface.get_width(),
            surface.get_height(), 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, pixels)

        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDisable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glEnable(GL.GL_TEXTURE_2D)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glPushMatrix()
        GL.glLoadIdentity()
        GL.glColor4f(1, 1, 1, 1)
        GL.glBegin(GL.GL_QUADS)
        GL.glTexCoord2f(0, 0); GL.glVertex2f(-1, -1)
        GL.glTexCoord2f(1, 0); GL.glVertex2f(1, -1)
        GL.glTexCoord2f(1, 1); GL.glVertex2f(1, 1)
        GL.glTexCoord2f(0, 1); GL.glVertex2f(-1, 1)
        GL.glEnd()
        GL.glPopMatrix()
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glPopMatrix()
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glDisable(GL.GL_TEXTURE_2D)
        GL.glDisable(GL.GL_BLEND)
        GL.glEnable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_DEPTH_TEST)

    def render(self, motors, overlay, viewport, iris_color=None):
        pose = self._motor_pose(motors)
        width, height = viewport
        GL.glViewport(0, 0, width, height)
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_NORMALIZE)
        GL.glEnable(GL.GL_LIGHTING)
        GL.glEnable(GL.GL_LIGHT0)
        GL.glEnable(GL.GL_COLOR_MATERIAL)
        GL.glColorMaterial(GL.GL_FRONT_AND_BACK, GL.GL_AMBIENT_AND_DIFFUSE)
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_POSITION, (0.5, 0.8, 1.0, 0.0))
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_AMBIENT, (0.28, 0.28, 0.3, 1.0))
        GL.glLightfv(GL.GL_LIGHT0, GL.GL_DIFFUSE, (0.82, 0.82, 0.82, 1.0))
        GL.glClearColor(0.055, 0.06, 0.08, 1.0)
        GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
        GL.glMatrixMode(GL.GL_PROJECTION)
        GL.glLoadIdentity()
        gluPerspective(38.0, width / height, 1.0, self.radius * 20.0)
        GL.glMatrixMode(GL.GL_MODELVIEW)
        GL.glLoadIdentity()
        GL.glTranslatef(0.0, 0.0, -self.distance)
        GL.glRotatef(self.pitch, 1.0, 0.0, 0.0)
        GL.glRotatef(self.yaw, 0.0, 1.0, 0.0)
        GL.glTranslatef(-self.center[0], -self.center[1], -self.center[2])
        GL.glEnableClientState(GL.GL_VERTEX_ARRAY)
        GL.glEnableClientState(GL.GL_NORMAL_ARRAY)
        for root in self.roots:
            self._draw_node(root, pose, iris_color)
        GL.glDisableClientState(GL.GL_VERTEX_ARRAY)
        GL.glDisableClientState(GL.GL_NORMAL_ARRAY)
        self._draw_overlay(overlay)
