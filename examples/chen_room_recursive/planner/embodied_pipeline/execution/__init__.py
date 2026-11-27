"""Release-only adapter: execution feedback helpers used by room-recursive v4.

The workspace package also exports a symbolic proxy executor and a robot backend
reservation that depend on unshipped modules. The release ships only
``navigation_outcome`` (a GO/ROS feedback reducer). Nothing here dispatches to a
robot, opens a TCP/ROS connection or infers physical arrival.
"""
