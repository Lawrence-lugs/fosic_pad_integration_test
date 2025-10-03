# Sky130 Padring Example

Example taken from [YosysHQ padring issue 9](https://github.com/YosysHQ/padring/issues/9)

Must target sky130_ef_io__** pads, not sky130_fd_io__** pads.
This is because the ef (Efabless) pads are corrected versions of the fd (foundry) pads.

https://github.com/YosysHQ/padring/issues/10 gds for this is broken

### Recommended flow

Run the commands in `run.sh`

### DRC

Confirm DRC clean