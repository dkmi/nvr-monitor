"""ONVIF PTZ through an advertised Media profile."""
import math
import re

from .onvif import Client, DEV, OnvifError, child_text, element, local

MEDIA = 'http://www.onvif.org/ver10/media/wsdl'
PTZ = 'http://www.onvif.org/ver20/ptz/wsdl'
SCHEMA = 'http://www.onvif.org/ver10/schema'
DIRECTIONS = {'left': (-1, 0), 'right': (1, 0), 'up': (0, 1),
              'down': (0, -1), 'zoom_in': (1,), 'zoom_out': (-1,)}


def named(root, name):
    return next((node for node in root.iter() if local(node.tag) == name), None)


class PTZClient(Client):
    def discover(self):
        self.connect()
        try:
            services = self.operation(self.device, DEV, 'GetServices', IncludeCapability='false')
            endpoints = {child_text(service, 'Namespace'): child_text(service, 'XAddr')
                         for service in services.iter() if local(service.tag) == 'Service'}
        except OnvifError as error:
            if str(error) != 'soap_fault':
                raise
            endpoints = {}
        if not (endpoints.get(MEDIA) and endpoints.get(PTZ)):
            caps = self.operation(self.device, DEV, 'GetCapabilities', Category='All')
            for namespace, name in ((MEDIA, 'Media'), (PTZ, 'PTZ')):
                capability = named(caps, name)
                if capability is not None:
                    endpoints.setdefault(namespace, child_text(capability, 'XAddr'))
        if not endpoints.get(MEDIA) or not endpoints.get(PTZ):
            raise OnvifError('ptz_unavailable')
        self.endpoint = self.safe_url(endpoints[PTZ])
        profiles = self.operation(self.safe_url(endpoints[MEDIA]), MEDIA, 'GetProfiles')
        candidates = [profile for profile in profiles.iter()
                      if local(profile.tag) == 'Profiles' and profile.get('token')]
        # A multi-channel encoder needs an explicit matching ONVIF profile.
        channel = self.camera.get('channel', 1)
        sources = list(dict.fromkeys(child_text(profile, 'SourceToken') for profile in candidates))
        if channel > len(sources) or (channel > 1 and not all(sources)):
            raise OnvifError('ptz_unavailable')
        for profile in candidates:
            configuration = named(profile, 'PTZConfiguration')
            if child_text(profile, 'SourceToken') == sources[channel - 1] and configuration is not None and configuration.get('token'):
                self.profile = profile.get('token')
                self.configuration_token = configuration.get('token')
                break
        else:
            raise OnvifError('ptz_unavailable')
        options = self.operation(self.endpoint, PTZ, 'GetConfigurationOptions',
                                 ConfigurationToken=configuration.get('token'))
        timeout = named(options, 'PTZTimeout')
        self.moves = {}
        for direction, axes in DIRECTIONS.items():
            kind = 'Zoom' if len(axes) == 1 else 'PanTilt'
            for command, prefix, suffix in (('RelativeMove', 'Relative', 'TranslationSpace'),
                                             ('ContinuousMove', 'Continuous', 'VelocitySpace')):
                space = named(options, prefix + kind + suffix)
                if space is None:
                    continue
                duration = ''
                if command == 'ContinuousMove':
                    duration = self.pulse_duration(timeout)
                    if not duration:
                        continue
                values = {}
                for axis, sign in zip(('x', 'y'), axes):
                    limits = named(space, axis.upper() + 'Range')
                    try:
                        low = float(child_text(limits, 'Min'))
                        high = float(child_text(limits, 'Max'))
                    except (ValueError, AttributeError):
                        break
                    if not (math.isfinite(low) and math.isfinite(high) and low <= 0 <= high):
                        break
                    value = (high if sign > 0 else low) * 0.25 if sign else 0
                    if sign and not value:
                        break
                    values[axis] = str(value)
                if len(values) == len(axes):
                    uri = child_text(space, 'URI')
                    if uri:
                        values['space'] = uri
                    self.moves[direction] = (command, kind, values, duration)
                    break

    @staticmethod
    def pulse_duration(timeout):
        if timeout is None:
            return ''
        limits = [re.fullmatch(r'PT(\d+(?:\.\d+)?)S', child_text(timeout, name))
                  for name in ('Min', 'Max')]
        if not all(limits):
            return ''
        low, high = (float(match[1]) for match in limits)
        seconds = min(max(0.5, low), high)
        return f'PT{seconds:g}S' if 0 < seconds <= 2 and low <= high else ''

    def operation(self, endpoint, namespace, command, **fields):
        body = element(namespace, command)
        body.extend(element(namespace, name, value) for name, value in fields.items())
        return self.call(endpoint, body, namespace + '/' + command, timeout=4)

    def presets(self):
        try:
            result = self.operation(self.endpoint, PTZ, 'GetPresets', ProfileToken=self.profile)
        except OnvifError:
            return None
        return [{'token': node.get('token'), 'name': child_text(node, 'Name', node.get('token'))}
                for node in result.iter() if local(node.tag) == 'Preset' and node.get('token')]

    def can_save_presets(self):
        try:
            configuration = self.operation(self.endpoint, PTZ, 'GetConfiguration',
                                           PTZConfigurationToken=self.configuration_token)
            token = child_text(configuration, 'NodeToken')
            if not token:
                return False
            node = self.operation(self.endpoint, PTZ, 'GetNode', NodeToken=token)
            return int(child_text(node, 'MaximumNumberOfPresets', '0')) > 0
        except (OnvifError, ValueError):
            return False

    def move(self, direction):
        if direction not in self.moves:
            raise OnvifError('ptz_unavailable')
        command, kind, values, duration = self.moves[direction]
        body = element(PTZ, command)
        body.append(element(PTZ, 'ProfileToken', self.profile))
        vector = element(PTZ, 'Velocity' if duration else 'Translation')
        axis = element(SCHEMA, kind)
        axis.attrib.update(values)
        vector.append(axis)
        body.append(vector)
        if duration:
            body.append(element(PTZ, 'Timeout', duration))
        self.call(self.endpoint, body, PTZ + '/' + command, timeout=4)
