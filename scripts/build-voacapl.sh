#!/bin/sh
# Bygger voacapl (VOACAP for Linux) fra kildekode og lager koeffisientfilene.
# Bruk: scripts/build-voacapl.sh <prefiks>   (krever gfortran, autoconf og automake)
# Etterpå: PATH=<prefiks>/bin:$PATH makeitshfbc   lager ~/itshfbc.
set -eu
PREFIX=$1
COMMIT=c12a98b348c39f36f2659b8b3aa97b86284c8a1d
SRC=$(mktemp -d)
git clone -q https://github.com/jawatson/voacapl.git "$SRC"
cd "$SRC"
git checkout -q "$COMMIT"
# Autotools-filene i repoet er laget med en eldre automake, så de lages på nytt.
rm -f aclocal.m4
aclocal && autoconf && automake --add-missing > /dev/null 2>&1
./configure -q --prefix="$PREFIX"
make -s -j"$(nproc)" > /dev/null
# `make install` lager også de binære koeffisientfilene. Verktøyene som gjør det
# tåler bare korte stier, så prefikset bør være kort (f.eks. ~/voacapl).
make -s install > /dev/null
test -f "$PREFIX/share/voacapl/itshfbc/coeffs/fof2CCIR.daw"
rm -rf "$SRC"
echo "voacapl $COMMIT installert i $PREFIX"
