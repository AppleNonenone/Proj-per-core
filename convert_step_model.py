"""Convert the Personality Core STEP assembly to a glTF binary for the simulator."""
import argparse
from pathlib import Path

import cadquery as cq


class UniqueNameAssembly(cq.Assembly):
    def add(self, arg, **kwargs):
        if isinstance(arg, cq.Assembly):
            name = kwargs.get("name") or arg.name
            if name in self.objects:
                suffix = 2
                while f"{name} ({suffix})" in self.objects:
                    suffix += 1
                kwargs["name"] = f"{name} ({suffix})"
        return super().add(arg, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step_file", type=Path)
    parser.add_argument("output_file", type=Path)
    args = parser.parse_args()
    if not args.step_file.is_file():
        parser.error(f"STEP file not found: {args.step_file}")

    args.output_file.parent.mkdir(parents=True, exist_ok=True)
    assembly = UniqueNameAssembly.importStep(str(args.step_file))
    assembly.export(
        str(args.output_file),
        exportType="GLB",
        tolerance=0.4,
        angularTolerance=0.4,
    )
    print(f"Exported {args.output_file}")


if __name__ == "__main__":
    main()
