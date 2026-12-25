"""Gets parts from shops, CAD sites and files into KiCad's libraries.

- :mod:`.part_lookup` finds a part by its number, :mod:`.lcsc_importer` has its drawings from EasyEDA.
- :mod:`.part_files` reads the files of CAD sites, :mod:`.simple_parts` draws resistors and the like with KiCad's own symbols.
- :mod:`.loaded_part` is a part before it is saved, :mod:`.same_part` compares it with the one that is there.
- :mod:`.part_library` saves it, so that KiCad finds all of it.
"""
