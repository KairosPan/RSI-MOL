"""Build the private calibration panel from the registered 100-row BACE1 pilot."""

import argparse
import csv
import hashlib
import io
import os
from pathlib import Path


PILOT_SHA256 = "cc03adb74765e5995c6fd4fdc1cfda7079f56d814b6fa04a2868b88bc66a8c13"
FIELDS = ("key", "smiles", "pilot_row", "role", "ic50_nm", "source", "inchikey")
ORDER = ("AZD3293", 42, "CHEMBL3897786", 80, "0KQ", 97, 28, "CHEMBL4112515",
         "CHEMBL4111546", "CHEMBL3653704", 78, 96, 85)


def read_references():
    with Path(__file__).with_name("references.csv").open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("Unexpected reference columns")
        rows = list(reader)
    by_key = {row["key"]: row for row in rows}
    if len(rows) != len(by_key) or set(by_key) != {key for key in ORDER if isinstance(key, str)}:
        raise ValueError("Reference roster differs from the registered panel")
    return by_key


def check_references(references):
    from rdkit import Chem

    for key, row in references.items():
        mol = Chem.MolFromSmiles(row["smiles"])
        if mol is None or Chem.MolToInchiKey(mol) != row["inchikey"]:
            raise ValueError(f"Reference structure and InChIKey differ for {key}")
        for stereo in Chem.FindPotentialStereo(mol):
            if stereo.type == Chem.StereoType.Atom_Tetrahedral and stereo.specified != Chem.StereoSpecified.Specified:
                raise ValueError(f"Reference {key} contains an unspecified tetrahedral center")
    print(f"Verified {len(references)} public reference structures with RDKit {Chem.rdBase.rdkitVersion}")


def make_panel(pilot_path, references):
    raw = pilot_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PILOT_SHA256:
        raise ValueError("Pilot CSV SHA-256 differs from the registered BACE1 pilot")
    pilot = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
    if len(pilot) != 100:
        raise ValueError("Expected 100 pilot molecules")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    for entry in ORDER:
        if isinstance(entry, int):
            row = pilot[entry - 1]
            writer.writerow(dict(key=f"P{entry:03d}", smiles=row["canonical_smiles"], pilot_row=entry,
                                 role="pilot", ic50_nm="", source=f"pilot_batch_01.csv#row={entry}",
                                 inchikey=row["inchikey"]))
        else:
            writer.writerow(references[entry])
    return output.getvalue().encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot_csv", nargs="?", type=Path)
    parser.add_argument("out_csv", nargs="?", type=Path)
    parser.add_argument("--check-references", action="store_true",
                        help="Verify all public SMILES and tetrahedral assignments with RDKit on CPU.")
    args = parser.parse_args()
    if (args.pilot_csv is None) != (args.out_csv is None) or not (args.pilot_csv or args.check_references):
        parser.error("Pass PILOT_CSV OUT_CSV, or use --check-references alone")
    refs = read_references()
    if args.check_references:
        check_references(refs)
    if args.pilot_csv:
        data = make_panel(args.pilot_csv, refs)
        with open(args.out_csv, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            stream.write(data)
        print(f"{len(ORDER)} molecules; panel SHA-256 {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
