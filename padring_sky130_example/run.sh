padring -v --lef $PDK_ROOT/sky130A/libs.ref/sky130_fd_io/lef/sky130_ef_io.lef --svg padring.svg --def padring.def padring.cfg

# Generate the GDS with Magic by reading the DEF file and writing out the GDS
# The magicrc file sets up the technology file for sky130A, so we can use it off the box.
# Also runs DRC to find the design clean
magic -dnull -noconsole -rcfile /foss/pdks/sky130A/libs.tech/magic/sky130A.magicrc magic.tcl