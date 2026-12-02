bl_info = {
    "name": "Irreplaceable",
    "author": "You",
    "version": (1, 0, 0),
    "blender": (5, 0, 0),
    "location": "File > Import; View3D > Add > Light",
    "description": "Source Engine asset importer",
    "doc_url": "https://github.com/GargoyleTech/Irreplaceable_Source-to-Blender",
    "tracker_url": "https://github.com/GargoyleTech/Irreplaceable_Source-to-Blender/issues",
    "category": "Import-Export",
}

# Blender reloads the entry point on F8 but keeps child modules cached.
from .reload import reload_components

reload_components(__package__)

from .ui.registration import register, unregister
