"""Builds the .blend test fixture inside Blender:

    blender -b --factory-startup --python testdata/make_blend.py -- <out.blend>

Scene in millimetres (scale_length 0.001): collection "Parts" holding a 20 mm
cube "Bracket" with a Bevel modifier and material "PLA Red", plus a 10 mm plane
"Sheet" (open surface: non-manifold) parented to the cube.
"""

import sys

import bpy

out = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.unit_settings.system = "METRIC"
sc.unit_settings.length_unit = "MILLIMETERS"
sc.unit_settings.scale_length = 0.001

parts = bpy.data.collections.new("Parts")
sc.collection.children.link(parts)

bpy.ops.mesh.primitive_cube_add(size=20, location=(0, 0, 10))
cube = bpy.context.active_object
cube.name = "Bracket"
for c in list(cube.users_collection):
    c.objects.unlink(cube)
parts.objects.link(cube)
bev = cube.modifiers.new("Bevel", "BEVEL")
bev.width = 1.0
bev.segments = 2
mat = bpy.data.materials.new("PLA Red")
mat.diffuse_color = (1, 0, 0, 1)
cube.data.materials.append(mat)
cube["print_role"] = "body"

bpy.ops.mesh.primitive_plane_add(size=10, location=(30, 0, 0))
plane = bpy.context.active_object
plane.name = "Sheet"
for c in list(plane.users_collection):
    c.objects.unlink(plane)
parts.objects.link(plane)
bpy.context.view_layer.update()
plane.parent = cube
plane.matrix_parent_inverse = cube.matrix_world.inverted()

bpy.ops.wm.save_as_mainfile(filepath=out)
