bl_info = {
    "name": "Mirror Forge",
    "author": "Jaskaran",
    "version": (7, 0, 0),
    "blender": (4, 0, 0),
    "category": "Object",
    "description": "Interactively mirror-duplicate selected objects across any axis with live preview.",
    "support": "COMMUNITY",
    "doc_url": "",
    "tracker_url": "",
}

import bpy
import re
import time
import math
from mathutils import Matrix, Vector
from bpy_extras.view3d_utils import location_3d_to_region_2d
import blf
import gpu
from gpu_extras.batch import batch_for_shader


# -------------------------------------------------------
# UTILS
# -------------------------------------------------------

def smart_name(name):
    """
    Handles common L/R naming conventions, case-insensitively.
    Strips trailing .NNN suffixes before matching.
    Falls back to _mirror if no pattern matched.
    """
    base, suffix = name, ""
    dot_num = re.search(r'(\.\d{3,})$', name)
    if dot_num:
        suffix = dot_num.group(1)
        base = name[:dot_num.start()]

    patterns = [
        (r'_[Ll]eft$',  '_right'), (r'_[Rr]ight$', '_left'),
        (r'_L$',        '_R'),     (r'_R$',         '_L'),
        (r'\.L$',       '.R'),     (r'\.R$',         '.L'),
        (r'-L$',        '-R'),     (r'-R$',          '-L'),
        (r'^[Ll]_',     'R_'),     (r'^[Rr]_',       'L_'),
    ]
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, base, flags=re.IGNORECASE)
        if result != base:
            return result + suffix

    if base.endswith("_mirror"):
        return base + suffix
    return base + "_mirror" + suffix


def get_pivot_matrix(context, mode, active_obj):
    if mode == 'WORLD':
        return Matrix.Translation((0, 0, 0))
    elif mode == 'CURSOR':
        return Matrix.Translation(context.scene.cursor.location)
    elif mode == 'ACTIVE' and active_obj:
        return active_obj.matrix_world.copy()
    return Matrix.Identity(4)


def get_mirror_matrix(axes_set):
    m = Matrix.Identity(4)
    if 'X' in axes_set:
        m = m @ Matrix.Scale(-1, 4, (1, 0, 0))
    if 'Y' in axes_set:
        m = m @ Matrix.Scale(-1, 4, (0, 1, 0))
    if 'Z' in axes_set:
        m = m @ Matrix.Scale(-1, 4, (0, 0, 1))
    return m


def mirror_matrix(obj, pivot_matrix, axes_set, space_mode):
    obj_mat    = obj.matrix_world.copy()
    mirror_mat = get_mirror_matrix(axes_set)
    local_mat  = pivot_matrix.inverted() @ obj_mat
    if space_mode == "LOCAL":
        rot        = local_mat.to_3x3().to_4x4()
        mirror_mat = rot @ mirror_mat @ rot.inverted()
    return pivot_matrix @ (mirror_mat @ local_mat)


def get_scene_scale(context):
    try:
        dist = context.region_data.view_distance
        return max(dist * 0.08, 0.5)
    except Exception:
        return 1.5


def get_theme_colors(context):
    try:
        theme    = context.preferences.themes[0].view_3d
        space_bg = theme.space.back
        r, g, b  = space_bg[0], space_bg[1], space_bg[2]
        bg       = (r * 0.3, g * 0.3, b * 0.3, 0.72)
        brightness = 0.299 * r + 0.587 * g + 0.114 * b
        text_val   = 0.15 if brightness > 0.5 else 0.90
        return bg, (text_val, text_val, text_val, 1.0)
    except Exception:
        return (0.0, 0.0, 0.0, 0.60), (0.88, 0.88, 0.88, 1.0)


# -------------------------------------------------------
# MODAL OPERATOR  (Mirror Forge — Object Mode)
# -------------------------------------------------------

class OBJECT_OT_mirror_forge(bpy.types.Operator):
    bl_idname  = "object.mirror_forge"
    bl_label   = "Mirror Forge"
    bl_description = (
        "Mirror-duplicate selected objects interactively.\n"
        "X/Y/Z: axis  |  Shift+X/Y/Z: multi-axis  |  TAB: space  |  "
        "P: pivot  |  I: instance  |  Ctrl+Z: undo step  |  "
        "Enter/LMB: confirm  |  Esc/RMB: cancel"
    )
    bl_options = {'REGISTER', 'UNDO'}

    axis: bpy.props.EnumProperty(
        name="Axis",
        items=[("X", "X", ""), ("Y", "Y", ""), ("Z", "Z", "")],
        default="X",
    )
    space_mode: bpy.props.EnumProperty(
        name="Space",
        items=[("GLOBAL", "Global", ""), ("LOCAL", "Local", "")],
        default="GLOBAL",
    )
    pivot_mode: bpy.props.EnumProperty(
        name="Pivot",
        items=[
            ("WORLD",      "World Origin",      "Mirror across the world origin"),
            ("CURSOR",     "3D Cursor",          "Mirror across the 3D cursor"),
            ("ACTIVE",     "Active Object",      "Mirror across the active object"),
            ("INDIVIDUAL", "Individual Origins", "Each object mirrors around its own origin"),
        ],
        default="WORLD",
    )
    use_instance: bpy.props.BoolProperty(name="Linked Instance", default=False)

    # -------------------------------------------------------
    # INVOKE
    # -------------------------------------------------------

    def invoke(self, context, event):
        if not context.selected_objects:
            self.report({'ERROR'}, "Select at least one object first.")
            return {'CANCELLED'}
        if context.area.type != 'VIEW_3D':
            self.report({'ERROR'}, "Mirror Forge must be run from the 3D Viewport.")
            return {'CANCELLED'}

        self.original_objects = list(context.selected_objects)
        self._multi           = len(self.original_objects) >= 2
        self.preview_objects  = []
        self.active_axes      = {self.axis}
        self._history         = []
        self._push_history()
        self._use_instance    = self.use_instance
        self._shader          = gpu.shader.from_builtin('UNIFORM_COLOR')

        self._handle_3d = bpy.types.SpaceView3D.draw_handler_add(
            self.draw_visuals, (context,), 'WINDOW', 'POST_VIEW'
        )
        self._handle_2d = bpy.types.SpaceView3D.draw_handler_add(
            self.draw_hud, (context,), 'WINDOW', 'POST_PIXEL'
        )
        self.create_preview(context)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    # -------------------------------------------------------
    # HISTORY
    # -------------------------------------------------------

    def _push_history(self):
        self._history.append((
            frozenset(self.active_axes),
            self.space_mode,
            self.pivot_mode,
            self._use_instance if hasattr(self, '_use_instance') else False,
        ))

    def _pop_history(self, context):
        if len(self._history) <= 1:
            return
        self._history.pop()
        axes, space, pivot, inst = self._history[-1]
        self.active_axes   = set(axes)
        self.space_mode    = space
        self.pivot_mode    = pivot
        self._use_instance = inst
        self.create_preview(context)

    # -------------------------------------------------------
    # PIVOT CYCLE
    # Individual Origins only available when 2+ objects selected
    # -------------------------------------------------------

    def cycle_pivot(self):
        order = ["WORLD", "CURSOR", "ACTIVE"]
        if self._multi:
            order.append("INDIVIDUAL")
        i = order.index(self.pivot_mode) if self.pivot_mode in order else 0
        self.pivot_mode = order[(i + 1) % len(order)]

    # -------------------------------------------------------
    # DRAW VISUALS
    # -------------------------------------------------------

    def draw_visuals(self, context):
        if not context.region_data:
            return

        active_obj = context.active_object

        # Individual Origins: draw a gizmo at each source object's origin
        if self.pivot_mode == 'INDIVIDUAL':
            origins = [obj.location.copy() for obj in self.original_objects]
        else:
            pivot   = get_pivot_matrix(context, self.pivot_mode, active_obj)
            origins = [pivot.translation.copy()]

        length = get_scene_scale(context)
        t      = time.time()

        if self.space_mode == "GLOBAL":
            axis_dirs = {
                "X": Vector((1, 0, 0)),
                "Y": Vector((0, 1, 0)),
                "Z": Vector((0, 0, 1)),
            }
        else:
            if not active_obj:
                return
            rot = active_obj.matrix_world.to_3x3()
            axis_dirs = {
                "X": rot @ Vector((1, 0, 0)),
                "Y": rot @ Vector((0, 1, 0)),
                "Z": rot @ Vector((0, 0, 1)),
            }

        shader = self._shader
        gpu.state.depth_test_set('NONE')
        gpu.state.blend_set('ALPHA')

        base_colors = {
            "X": (0.9, 0.15, 0.15),
            "Y": (0.15, 0.85, 0.15),
            "Z": (0.15, 0.45, 1.0),
        }

        for origin in origins:
            for axis_key, direction in axis_dirs.items():
                active = axis_key in self.active_axes
                if active:
                    pulse = 0.75 + 0.25 * math.sin(t * 4.0)
                    color = (pulse, pulse, pulse, 1.0)
                    gpu.state.line_width_set(4.0)
                else:
                    r, g, b = base_colors[axis_key]
                    color   = (r, g, b, 0.7)
                    gpu.state.line_width_set(2.0)

                end   = origin + direction * length
                tip   = origin + direction * (length * 1.12)
                perp  = direction.cross(Vector((0, 0, 1)))
                if perp.length < 0.001:
                    perp = direction.cross(Vector((0, 1, 0)))
                perp.normalize()
                arrow_w = length * 0.07

                batch = batch_for_shader(shader, 'LINES', {"pos": [origin, end]})
                shader.bind()
                shader.uniform_float("color", color)
                batch.draw(shader)

                arrow_batch = batch_for_shader(shader, 'LINES', {
                    "pos": [end + perp * arrow_w, tip, end - perp * arrow_w, tip]
                })
                shader.bind()
                shader.uniform_float("color", color)
                arrow_batch.draw(shader)

            plane_size = length * 1.6
            for axis_key in self.active_axes:
                normal = axis_dirs[axis_key]
                up     = Vector((0, 0, 1))
                if abs(normal.dot(up)) > 0.99:
                    up = Vector((0, 1, 0))
                tang1 = normal.cross(up).normalized()
                tang2 = normal.cross(tang1).normalized()

                c1 = origin + ( tang1 + tang2) * plane_size
                c2 = origin + (-tang1 + tang2) * plane_size
                c3 = origin + (-tang1 - tang2) * plane_size
                c4 = origin + ( tang1 - tang2) * plane_size

                r, g, b     = base_colors[axis_key]
                plane_alpha = 0.10 + 0.05 * math.sin(t * 2.0)

                plane_batch = batch_for_shader(shader, 'TRIS', {
                    "pos": [c1, c2, c3, c1, c3, c4]
                })
                shader.bind()
                shader.uniform_float("color", (r, g, b, plane_alpha))
                plane_batch.draw(shader)

                gpu.state.line_width_set(1.5)
                border_batch = batch_for_shader(shader, 'LINES', {
                    "pos": [c1, c2, c2, c3, c3, c4, c4, c1]
                })
                shader.bind()
                shader.uniform_float("color", (r, g, b, 0.45))
                border_batch.draw(shader)

        gpu.state.line_width_set(1.0)
        gpu.state.depth_test_set('LESS_EQUAL')
        gpu.state.blend_set('NONE')

    # -------------------------------------------------------
    # HUD
    # -------------------------------------------------------

    def draw_hud(self, context):
        font_id = 0
        pad     = 10
        line_h  = 22
        box_x   = 16
        box_y   = 16

        bg_color, text_color = get_theme_colors(context)

        axis_colors_rgb = {
            "X": (1.0, 0.35, 0.35),
            "Y": (0.35, 1.0, 0.35),
            "Z": (0.45, 0.65, 1.0),
        }

        axes_str   = "+".join(sorted(self.active_axes)) if self.active_axes else "None"
        inst_str   = "Linked" if self._use_instance else "Copy"
        active_obj = context.active_object
        pivot_warn = (self.pivot_mode == 'ACTIVE' and not active_obj)

        tr, tg, tb, ta = text_color
        dim_alpha      = ta * 0.65

        # ── Keybadge helpers ─────────────────────────────────────
        KEY_BG    = (0.88, 0.88, 0.88, 0.95)
        KEY_FG    = (0.08, 0.08, 0.08, 1.00)
        KEY_PAD_X = 4
        KEY_PAD_Y = 2

        def _row_width(tokens):
            blf.size(font_id, 11)
            w = 0
            for kind, text in tokens:
                tw = blf.dimensions(font_id, text)[0]
                if kind == 'key':
                    w += tw + KEY_PAD_X * 2 + 5
                elif kind == 'sep':
                    w += blf.dimensions(font_id, " · ")[0]
                else:
                    w += tw
            return w

        def _draw_row(x, y, tokens):
            blf.size(font_id, 11)
            sh = gpu.shader.from_builtin('UNIFORM_COLOR')
            cx = x
            for kind, text in tokens:
                tw, th = blf.dimensions(font_id, text)
                if kind == 'key':
                    bx1, bx2 = cx, cx + tw + KEY_PAD_X * 2
                    by1, by2 = y - KEY_PAD_Y, y + th + KEY_PAD_Y
                    gpu.state.blend_set('ALPHA')
                    verts = [(bx1,by1),(bx2,by1),(bx2,by2),(bx1,by2)]
                    b = batch_for_shader(sh,'TRIS',{"pos":verts},indices=[(0,1,2),(0,2,3)])
                    sh.bind(); sh.uniform_float("color", KEY_BG); b.draw(sh)
                    gpu.state.blend_set('NONE')
                    blf.color(font_id, *KEY_FG)
                    blf.position(font_id, cx + KEY_PAD_X, y, 0)
                    blf.draw(font_id, text)
                    cx += tw + KEY_PAD_X * 2 + 5
                elif kind == 'sep':
                    sep = " · "
                    blf.color(font_id, tr, tg, tb, dim_alpha * 0.5)
                    blf.position(font_id, cx, y, 0)
                    blf.draw(font_id, sep)
                    cx += blf.dimensions(font_id, sep)[0]
                else:
                    blf.color(font_id, tr, tg, tb, dim_alpha)
                    blf.position(font_id, cx, y, 0)
                    blf.draw(font_id, text)
                    cx += tw

        pivot_desc = "Pivot (+ Indiv.)" if self._multi else "Pivot"

        row1 = [
            ('key','X'),('key','Y'),('key','Z'),('desc','  Switch Axis'),
            ('sep',''),
            ('key','Shift+X'),('key','Shift+Y'),('key','Shift+Z'),('desc','  All Except'),
        ]
        row2 = [
            ('key','TAB'),('desc',' Space'),('sep',''),
            ('key','P'),('desc',f' {pivot_desc}'),('sep',''),
            ('key','I'),('desc',' Instance'),('sep',''),
            ('key','Ctrl+Z'),('desc',' Undo'),
        ]
        row3 = [
            ('key','Enter'),('key','LMB'),('desc','  Confirm'),
            ('sep',''),
            ('key','Esc'),('key','RMB'),('desc','  Cancel'),
        ]

        blf.size(font_id, 11)
        row1_w = _row_width(row1)
        row2_w = _row_width(row2)
        row3_w = _row_width(row3)

        blf.size(font_id, 14)
        status_str = f"Axis: {axes_str}   Space: {self.space_mode}   Pivot: {self.pivot_mode}   Mode: {inst_str}"
        status_w   = blf.dimensions(font_id, status_str)[0]

        warn_str = ""
        warn_w   = 0
        if pivot_warn:
            blf.size(font_id, 12)
            warn_str = "⚠ No active object — pivot falling back to World Origin"
            warn_w   = blf.dimensions(font_id, warn_str)[0]

        box_w       = max(status_w, row1_w, row2_w, row3_w, warn_w) + pad * 2
        extra_lines = 1 if pivot_warn else 0
        box_h       = line_h * (3 + extra_lines) + pad * 2 + 4

        bg_shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        bg_verts  = [
            (box_x,         box_y),
            (box_x + box_w, box_y),
            (box_x + box_w, box_y + box_h),
            (box_x,         box_y + box_h),
        ]
        gpu.state.blend_set('ALPHA')
        bg_batch = batch_for_shader(bg_shader, 'TRIS', {"pos": bg_verts},
                                    indices=[(0, 1, 2), (0, 2, 3)])
        bg_shader.bind()
        bg_shader.uniform_float("color", bg_color)
        bg_batch.draw(bg_shader)
        gpu.state.blend_set('NONE')

        y_offset = box_y + pad
        _draw_row(box_x + pad, y_offset, row3);  y_offset += line_h
        _draw_row(box_x + pad, y_offset, row2);  y_offset += line_h
        _draw_row(box_x + pad, y_offset, row1);  y_offset += line_h

        if pivot_warn:
            blf.size(font_id, 12)
            blf.color(font_id, 1.0, 0.75, 0.2, 1.0)
            blf.position(font_id, box_x + pad, y_offset, 0)
            blf.draw(font_id, warn_str)
            y_offset += line_h

        blf.size(font_id, 14)
        x_cursor = box_x + pad
        y_status = y_offset

        def draw_segment(text, color_rgb=None, alpha=1.0):
            nonlocal x_cursor
            blf.color(font_id, *(color_rgb if color_rgb else (tr, tg, tb)), alpha if not color_rgb else 1.0)
            blf.position(font_id, x_cursor, y_status, 0)
            blf.draw(font_id, text)
            x_cursor += blf.dimensions(font_id, text)[0]

        draw_segment("Axis: ")
        for i, ak in enumerate(sorted(self.active_axes)):
            if i > 0:
                draw_segment("+")
            draw_segment(ak, color_rgb=axis_colors_rgb[ak])
        draw_segment(f"   Space: {self.space_mode}   Pivot: {self.pivot_mode}   Mode: ")
        draw_segment(inst_str, color_rgb=(0.9, 0.75, 0.2) if self._use_instance else None)

        region = context.region
        rv3d   = context.region_data
        blf.size(font_id, 11)

        for obj in self.preview_objects:
            pos_2d = location_3d_to_region_2d(region, rv3d, obj.location)
            if pos_2d is None:
                continue
            label  = obj.name
            lw, lh = blf.dimensions(font_id, label)
            lx = pos_2d.x + 10
            ly = pos_2d.y + 10

            gpu.state.blend_set('ALPHA')
            lb_shader = gpu.shader.from_builtin('UNIFORM_COLOR')
            lb_verts  = [
                (lx - 3,      ly - 3),
                (lx + lw + 3, ly - 3),
                (lx + lw + 3, ly + lh + 3),
                (lx - 3,      ly + lh + 3),
            ]
            lb_batch = batch_for_shader(lb_shader, 'TRIS', {"pos": lb_verts},
                                        indices=[(0, 1, 2), (0, 2, 3)])
            lb_shader.bind()
            lb_shader.uniform_float("color", (*bg_color[:3], 0.65))
            lb_batch.draw(lb_shader)
            gpu.state.blend_set('NONE')

            blf.color(font_id, 1.0, 0.6, 0.15, 1.0)
            blf.position(font_id, lx, ly, 0)
            blf.draw(font_id, label)

    # -------------------------------------------------------
    # PREVIEW
    # -------------------------------------------------------

    def create_preview(self, context):
        self.clear_preview()
        if not self.active_axes:
            return

        active_obj   = context.active_object
        shared_pivot = get_pivot_matrix(context, self.pivot_mode, active_obj)

        for obj in self.original_objects:
            pivot = obj.matrix_world.copy() if self.pivot_mode == 'INDIVIDUAL' else shared_pivot

            if self._use_instance:
                new_obj = obj.copy()
            else:
                new_obj      = obj.copy()
                new_obj.data = obj.data.copy() if hasattr(obj.data, "copy") else obj.data

            new_obj.name = smart_name(obj.name)

            linked = False
            for coll in obj.users_collection:
                coll.objects.link(new_obj)
                linked = True
            if not linked:
                context.collection.objects.link(new_obj)

            new_obj.matrix_world      = mirror_matrix(obj, pivot, self.active_axes, self.space_mode)
            new_obj["_mf_orig_color"] = list(obj.color)
            new_obj["_mf_src_name"]   = obj.name
            new_obj.color             = (1.0, 0.5, 0.1, 0.7)
            new_obj.display_type      = 'SOLID'
            self.preview_objects.append(new_obj)

    def clear_preview(self):
        for obj in getattr(self, "preview_objects", []):
            if obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        self.preview_objects = []

    def finish(self, context, confirmed):
        if not confirmed:
            self.clear_preview()
        else:
            for obj in self.preview_objects:
                obj.color        = (1.0, 1.0, 1.0, 1.0)
                obj.display_type = 'TEXTURED'

            # ── Bake mirror so "clear rotation" gives the source's pose ────
            # Strategy: build a target matrix with the SOURCE's rotation+scale
            # at the MIRRORED location, then transform vertices in local space
            # so the rendered geometry still matches the mirrored preview.
            # This means clearing the duplicate's rotation behaves identically
            # to clearing the source's rotation, just at a different location.
            meshes_processed = set()

            for obj in self.preview_objects:
                src_name = obj.get("_mf_src_name", "")
                src_obj  = bpy.data.objects.get(src_name)
                is_unique_mesh = (
                    src_obj
                    and obj.type == 'MESH'
                    and obj.data
                    and obj.data.users == 1
                )
                if is_unique_mesh:
                    # Currently obj.matrix_world is the mirrored matrix
                    # (with axis flip baked into the 3x3).
                    mirrored_world = obj.matrix_world.copy()

                    # ── Decompose mirrored.3x3 = target_rot · flip ─────────
                    # where flip is a pure axis-aligned reflection (det=-1)
                    # and target_rot is a PROPER rotation (det=+1).
                    # The flip is determined by the active mirror axes (in
                    # the appropriate space).  This split lets clearing the
                    # rotation on the duplicate produce a result consistent
                    # with clearing rotation on the source.
                    src_loc, src_rot_q, src_scale = src_obj.matrix_world.decompose()
                    src_rot3 = src_rot_q.to_matrix()

                    # Build the flip matrix in the correct space
                    if self.space_mode == "GLOBAL":
                        # Flip is in world space, but we need it in target's
                        # local space.  Since target_rot = flip_w · src_rot · flip_l
                        # we'll compute the local flip from the relationship.
                        flip_w = Matrix.Identity(3)
                        if 'X' in self.active_axes: flip_w[0][0] = -1
                        if 'Y' in self.active_axes: flip_w[1][1] = -1
                        if 'Z' in self.active_axes: flip_w[2][2] = -1
                        # Reflected rotation: R' = flip_w · R · flip_w
                        target_rot3 = flip_w @ src_rot3 @ flip_w
                    else:
                        # LOCAL: mirror is in the source's local axes.
                        # mirrored_world.3x3 = src_rot · flip_local · scale
                        # so target_rot = src_rot, and the flip stays local.
                        target_rot3 = src_rot3.copy()

                    target_loc   = mirrored_world.to_translation()
                    target_world = (
                        Matrix.Translation(target_loc)
                        @ target_rot3.to_4x4()
                        @ Matrix.Diagonal(src_scale).to_4x4()
                    )

                    # Vertex transform that preserves world appearance while
                    # changing the matrix from mirrored_world to target_world.
                    # By construction this is now a pure axis-aligned flip.
                    vert_xform = target_world.inverted() @ mirrored_world

                    mesh = obj.data
                    if mesh.name not in meshes_processed:
                        meshes_processed.add(mesh.name)
                        for v in mesh.vertices:
                            v.co = vert_xform @ v.co
                        if vert_xform.to_3x3().determinant() < 0:
                            for poly in mesh.polygons:
                                poly.flip()
                        mesh.update()

                    obj.matrix_world = target_world

                if "_mf_orig_color" in obj:
                    del obj["_mf_orig_color"]
                if "_mf_src_name" in obj:
                    del obj["_mf_src_name"]

            bpy.ops.object.select_all(action='DESELECT')
            for obj in self.preview_objects:
                obj.select_set(True)
            if self.preview_objects:
                context.view_layer.objects.active = self.preview_objects[0]

        bpy.types.SpaceView3D.draw_handler_remove(self._handle_3d, 'WINDOW')
        bpy.types.SpaceView3D.draw_handler_remove(self._handle_2d, 'WINDOW')

    # -------------------------------------------------------
    # MODAL
    # -------------------------------------------------------

    def modal(self, context, event):
        context.area.tag_redraw()

        if event.type in {
            'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE',
            'NUMPAD_0', 'NUMPAD_1', 'NUMPAD_3', 'NUMPAD_7',
            'NUMPAD_2', 'NUMPAD_4', 'NUMPAD_6', 'NUMPAD_8',
            'NUMPAD_5', 'NUMPAD_PERIOD',
        }:
            return {'PASS_THROUGH'}

        if event.type in {'X', 'Y', 'Z'} and event.value == 'PRESS' and not event.ctrl:
            self._push_history()
            if event.shift:
                # Shift+X = Y+Z  |  Shift+Y = X+Z  |  Shift+Z = X+Y
                self.active_axes = {'X', 'Y', 'Z'} - {event.type}
            else:
                self.active_axes = {event.type}
                self.axis = event.type
            self.create_preview(context)

        elif event.type == 'TAB' and event.value == 'PRESS':
            self._push_history()
            self.space_mode = "LOCAL" if self.space_mode == "GLOBAL" else "GLOBAL"
            self.create_preview(context)

        elif event.type == 'P' and event.value == 'PRESS':
            self._push_history()
            self.cycle_pivot()
            self.create_preview(context)

        elif event.type == 'I' and event.value == 'PRESS':
            self._push_history()
            self._use_instance = not self._use_instance
            self.use_instance  = self._use_instance
            self.create_preview(context)

        elif event.type == 'Z' and event.ctrl and event.value == 'PRESS':
            self._pop_history(context)

        elif event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            count    = len(self.preview_objects)
            axes_str = "+".join(sorted(self.active_axes))
            mode_str = "instance" if self._use_instance else "copy"
            self.finish(context, confirmed=True)
            self.report({'INFO'}, f"Mirror Forge: {count} object(s) mirrored on {axes_str} as {mode_str}.")
            return {'FINISHED'}

        elif event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            self.finish(context, confirmed=False)
            return {'CANCELLED'}

        return {'RUNNING_MODAL'}


# -------------------------------------------------------
# PANELS
# -------------------------------------------------------

class VIEW3D_PT_mirror_forge(bpy.types.Panel):
    bl_label       = "Mirror Forge"
    bl_idname      = "VIEW3D_PT_mirror_forge"
    bl_space_type  = "VIEW_3D"
    bl_region_type = "UI"
    bl_category    = "Mirror Forge"

    def draw(self, context):
        layout = self.layout

        row = layout.row()
        row.scale_y = 1.4
        row.operator("object.mirror_forge", icon='MOD_MIRROR', text="Mirror Forge")
        layout.label(text="Interactive — use keyboard shortcuts while running.", icon='INFO')

        layout.separator()

        box = layout.box()
        box.label(text="Quick Presets", icon='PRESET')
        col = box.column(align=True)
        for label, axis, pivot in [
            ("Mirror X  (World)",  "X", "WORLD"),
            ("Mirror Y  (World)",  "Y", "WORLD"),
            ("Mirror Z  (World)",  "Z", "WORLD"),
            ("Mirror X  (Cursor)", "X", "CURSOR"),
            ("Mirror X  (Active)", "X", "ACTIVE"),
        ]:
            op = col.operator("object.mirror_forge", text=label, icon='DOT')
            op.axis       = axis
            op.pivot_mode = pivot

        layout.separator()

        box = layout.box()
        col = box.column(align=True)
        col.label(text="Keyboard Controls", icon='KEYINGSET')
        col.separator(factor=0.5)
        for key, desc in [
            ("X / Y / Z",     "Switch Axis"),
            ("Shift+X/Y/Z",   "All Axes Except"),
            ("TAB",           "Toggle Global / Local"),
            ("P",             "Cycle Pivot Point"),
            ("",              "  ↳ Indiv. Origins: 2+ objects"),
            ("I",             "Toggle Instance / Copy"),
            ("Ctrl + Z",      "Undo Last Change"),
            ("Enter / LMB",   "Confirm"),
            ("Esc / RMB",     "Cancel"),
        ]:
            row = col.row()
            if not key:
                sub = row.row()
                sub.enabled = False
                sub.label(text=desc)
            else:
                row.label(text=key)
                sub = row.row()
                sub.alignment = 'RIGHT'
                sub.label(text=desc)


# -------------------------------------------------------
# KEYMAP
# -------------------------------------------------------

addon_keymaps = []


def register_keymap():
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if not kc:
        return
    km  = kc.keymaps.new(name='Object Mode', space_type='EMPTY')
    kmi = km.keymap_items.new(
        "object.mirror_forge", type='M', value='PRESS', shift=True, ctrl=True,
    )
    addon_keymaps.append((km, kmi))


def unregister_keymap():
    for km, kmi in addon_keymaps:
        km.keymap_items.remove(kmi)
    addon_keymaps.clear()


# -------------------------------------------------------
# REGISTER
# -------------------------------------------------------

classes = (
    OBJECT_OT_mirror_forge,
    VIEW3D_PT_mirror_forge,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    register_keymap()


def unregister():
    unregister_keymap()
    for c in reversed(classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
    