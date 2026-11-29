"""RGB pixels used by the ResNet ensemble, before tensor normalization."""
from PIL import Image


# Archived manifests from 1daa885 and 81f62d2, keyed by the model's immutable fingerprint.
_ARCHIVED_SIZES = {
    "23b7454cf3a5db8f": (384, 415),
    "3f88944d1c844c73": (224, 224),
    "739cac84d48250d4": (384, 415),
    "2fd412e88468145d": (384, 415),
}


def saved_input_spec(model):
    if "input_spec" in model:
        return model["input_spec"]
    sizes = _ARCHIVED_SIZES.get(model.get("version"))
    if sizes:
        return {"size": sizes[0], "zoom": sizes[1]}
    return None


def input_image(image, size, resize_to):
    resized = image.resize((resize_to, resize_to), Image.Resampling.BILINEAR)
    if resize_to == size:
        return resized
    # torchvision CenterCrop rounds the half-pixel offset to the nearest even integer.
    offset = round((resize_to - size) / 2)
    return resized.crop((offset, offset, offset + size, offset + size))
