from math import acos, sqrt

def litres(h, D, L, k=1.0):
    R = D / 2
    h = max(0, min(h, D))
    a = R*R*acos((R-h)/R) - (R-h)*sqrt(2*R*h - h*h)
    return k * a * L / 1e6