"""Closes again the protected-area rings tools/protected.py opens for the Mapsforge writer, for Planetiler.

tools/protected.py ends every closed boundary on a node of its own, at the place of the first node (the Mapsforge
writer would cut a closed way into tile squares). That node's id is above 10^12, and Planetiler keeps node locations in
an array by id: a way referring to such a node fails ("Error processing OSM Way ...") and the whole boundary is left
out of the tiles. Planetiler draws a closed line as a line, so here the ring ends on its first node again and the extra
nodes are dropped. The name points (nodes with tags) stay: a point is read without the location array.

Usage: python3 -I close_rings.py prot.osm.pbf out.osm.pbf
"""
import sys

import osmium

# Ids the data tools give to objects of their own (tools/trails.py, protected.py, extra_pois.py: 10^12 and up).
OWN_IDS = 10 ** 12


def main(src, out):
    extra = {}
    for n in osmium.FileProcessor(src, osmium.osm.NODE):
        if n.id >= OWN_IDS and not n.tags:
            extra[n.id] = (n.location.lon, n.location.lat)
    closed = 0
    with osmium.SimpleWriter(out, overwrite=True) as w:
        for o in osmium.FileProcessor(src):
            if o.is_node():
                if o.id not in extra:
                    w.add_node(o)
            elif o.is_way():
                refs = [n.ref for n in o.nodes]
                inside = [r for r in refs if r in extra]
                if inside:
                    if inside != [refs[-1]] or len(refs) < 3:
                        raise SystemExit(f'way {o.id}: own node not at the end of a ring: {inside}')
                    refs[-1] = refs[0]
                    closed += 1
                    w.add_way(o.replace(nodes=refs))
                else:
                    w.add_way(o)
            else:
                w.add_relation(o)
    print(f'protected-area rings closed again: {closed}, own nodes dropped: {len(extra)}')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
