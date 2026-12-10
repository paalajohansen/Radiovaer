#!/bin/sh
# Pakker voacapl for webserveren, som ikke har Fortran: et statisk lenket program (virker på
# enhver x86-64 Linux) og en ferdig itshfbc-mappe uten symlenker. Timesjobben på serveren
# (backend/radiovaer/serverjobb.py) bruker pakken fra <nettmappe>/_jobb/voacap/.
# Bruk: scripts/package-voacapl.sh <utmappe>   (krever gfortran, autoconf og automake)
set -eu
OUT=$1
PREFIX=$(mktemp -d /tmp/vls.XXXXXX)
FAKEHOME=$(mktemp -d)
LDFLAGS="-static" "$(dirname "$0")/build-voacapl.sh" "$PREFIX"
HOME="$FAKEHOME" "$PREFIX/bin/makeitshfbc" > /dev/null
# Bygges ferdig i en egen mappe og flyttes på plass til slutt, så en halvferdig pakke aldri brukes.
TMP="$OUT.tmp"
rm -rf "$TMP"
mkdir -p "$TMP"
cp -RL "$FAKEHOME/itshfbc" "$TMP/itshfbc"
cp "$PREFIX/bin/voacapl" "$TMP/voacapl"
strip "$TMP/voacapl"
chmod 755 "$TMP/voacapl"
test -f "$TMP/itshfbc/coeffs/fof2CCIR.daw"
file "$TMP/voacapl" | grep -q "statically linked" || { echo "voacapl er ikke statisk lenket"; exit 1; }
rm -rf "$PREFIX" "$FAKEHOME" "$OUT"
mv "$TMP" "$OUT"
echo "voacapl pakket i $OUT ($(du -sh "$OUT" | cut -f1))"
